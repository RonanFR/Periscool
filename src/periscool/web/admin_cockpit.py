import os
import inspect
from functools import wraps

import httpx
import taipy.gui.builder as tgb
from taipy.gui import State, notify

from periscool.web.cockpit_transport import (
    ApiError,
    AuthenticatedGui,
    api,
    transport_from_environment,
)

MODULE_FRAME = inspect.currentframe()
TableData = dict[str, list[str | int | bool | None]]
students: TableData = {"id": [], "prenom": [], "nom": [], "classe": [], "version": []}
selection: list[int] = []
years: list[str] = []
selected_year = ""
active_year = ""
new_year = ""
search = ""
school_class = ""
classes: list[str] = []
student_id = ""
first_name = ""
last_name = ""
student_class = ""
student_version = 0
answer_version = 0
canteen_monday = "inconnu"
canteen_tuesday = "inconnu"
canteen_thursday = "inconnu"
canteen_friday = "inconnu"
baseline_options = ["oui", "non", "inconnu"]
override_options = ["heritage", "oui", "non"]
rankings: TableData = {"id": [], "activite": [], "rang": []}
overrides: TableData = {
    "periode": [],
    "jour": [],
    "valeur": [],
    "base": [],
    "effective": [],
}
periods: TableData = {"id": [], "debut": [], "fin": []}
activities: TableData = {"id": [], "nom": [], "duree": []}
editing_enabled = False
is_active = False
configurable = False
configuration_version = 0
delete_ticket = ""
delete_snapshot = ""
delete_ids: list[str] = []
delete_message = ""
confirm_delete = False
confirm_activate = False
confirm_link = False
private_link = ""
school_imports = ""
advanced_imports = ""
exports = ""


def columns(rows: list[dict], names: list[str]) -> dict:
    return {name: [row.get(name, "") for row in rows] for name in names}


def rows(data, names: list[str]) -> list[dict]:
    return [
        {name: data[name][index] for name in names}
        for index in range(len(data[names[0]]))
    ]


def guarded(function):
    @wraps(function)
    def callback(
        state: State, var_name: str | None = None, payload: dict | None = None
    ):
        try:
            # Taipy 4.1 dispatches by __code__.co_argcount, not the wrapped signature.
            function(*(state, var_name, payload)[: function.__code__.co_argcount])
        except (ApiError, ValueError) as error:
            notify(state, "error", str(error))

    return callback


def refresh_students(state: State):
    data = api("GET", "/students")
    search_key = state.search.strip().casefold()
    data = [
        row
        for row in data
        if search_key in (row["prenom"] + " " + row["nom"]).casefold()
        and (
            not state.school_class
            or state.school_class == "Toutes"
            or row["classe"] == state.school_class
        )
    ]
    state.students = columns(data, ["id", "prenom", "nom", "classe", "version"])
    state.selection = []
    state.delete_ticket = ""
    state.delete_message = ""


def refresh_year(state: State):
    state.private_link = ""
    state.confirm_activate = False
    state.confirm_link = False
    if not state.selected_year:
        state.is_active = False
        state.configurable = False
        return
    data = api("GET", f"/years/{state.selected_year}")
    state.is_active = state.selected_year == state.active_year
    state.configurable = data["configurable"]
    state.configuration_version = data["version"]
    state.editing_enabled = data["editing_enabled"]
    state.periods = columns(data["periods"], ["id", "debut", "fin"])
    state.activities = columns(data["activities"], ["id", "nom", "duree"])
    year = state.selected_year
    state.school_imports = f"[Importer élèves/classes](/imports/classes/{year}) · [Importer présence cantine](/imports/cantine/{year})"
    state.advanced_imports = (
        f"[Importer classements](/imports/classements/{year}) · [Importer dérogations](/imports/derogations/{year})"
        if state.is_active
        else "Année passée : consultation uniquement."
    )
    state.exports = " · ".join(
        f"[Exporter {label}](/download/{kind}/{year})"
        for kind, label in (
            ("classes", "élèves/classes"),
            ("cantine", "cantine"),
            ("classements", "classements"),
            ("derogations", "dérogations"),
        )
    )
    if state.student_id:
        load_detail(state)


def initialize(state: State):
    data = api("GET", "/configuration")
    state.years = [str(year) for year in data["years"]]
    state.active_year = (
        str(data["active_year"]) if data["active_year"] is not None else ""
    )
    state.classes = ["Toutes", *data["classes"]]
    state.selected_year = state.active_year or (state.years[0] if state.years else "")
    refresh_students(state)
    refresh_year(state)


@guarded
def on_init(state: State):
    initialize(state)


@guarded
def on_filter(state: State, *args):
    refresh_students(state)


@guarded
def on_year(state: State, *args):
    refresh_year(state)


def load_detail(state: State):
    data = api("GET", f"/students/{state.student_id}/years/{state.selected_year}")
    state.first_name, state.last_name, state.student_class = (
        data["prenom"],
        data["nom"],
        data["classe"],
    )
    state.student_version, state.answer_version = (
        data["student_version"],
        data["version"],
    )
    for day, field in (
        (0, "canteen_monday"),
        (1, "canteen_tuesday"),
        (3, "canteen_thursday"),
        (4, "canteen_friday"),
    ):
        value = data["canteen"].get(str(day))
        setattr(state, field, "inconnu" if value is None else "oui" if value else "non")
    state.rankings = columns(
        [
            {"id": row["id"], "activite": row["name"], "rang": row["rank"] or ""}
            for row in data["activities"]
        ],
        ["id", "activite", "rang"],
    )
    state.overrides = columns(
        [
            {
                "periode": row["period_id"],
                "jour": row["weekday"],
                "valeur": "heritage"
                if row["override"] is None
                else "oui"
                if row["override"]
                else "non",
                "base": "inconnu"
                if row["school_baseline"] is None
                else "oui"
                if row["school_baseline"]
                else "non",
                "effective": "oui"
                if (
                    row["override"]
                    if row["override"] is not None
                    else row["school_baseline"]
                    if row["school_baseline"] is not None
                    else True
                )
                else "non",
            }
            for row in data["availability_info"]
        ],
        ["periode", "jour", "valeur", "base", "effective"],
    )
    state.private_link = ""
    state.confirm_link = False


@guarded
def select_student(state: State, var_name: str, payload: dict):
    index = int(payload["index"])
    if not 0 <= index < len(state.students["id"]):
        raise ValueError("Élève introuvable ; actualisez la liste.")
    selected = list(state.selection)
    if index in selected:
        selected.remove(index)
    else:
        selected.append(index)
    state.selection = selected
    state.delete_ticket = ""
    state.delete_message = ""
    state.confirm_delete = False


@guarded
def open_student(state: State):
    if len(state.selection) != 1:
        raise ValueError("Cliquez sur un seul élève dans la liste.")
    if not state.selected_year:
        raise ValueError("Sélectionnez une année.")
    state.student_id = state.students["id"][state.selection[0]]
    load_detail(state)


@guarded
def new_student(state: State):
    state.student_id = ""
    state.first_name = state.last_name = state.student_class = ""
    state.student_version = 0
    state.rankings = {"id": [], "activite": [], "rang": []}
    state.overrides = {
        "periode": [],
        "jour": [],
        "valeur": [],
        "base": [],
        "effective": [],
    }
    for field in (
        "canteen_monday",
        "canteen_tuesday",
        "canteen_thursday",
        "canteen_friday",
    ):
        setattr(state, field, "inconnu")
    state.private_link = ""


@guarded
def save_school_data(state: State):
    values = {"oui": True, "non": False, "inconnu": None}
    body = {
        "first_name": state.first_name,
        "last_name": state.last_name,
        "class_name": state.student_class,
        "expected_version": state.student_version if state.student_id else None,
        "canteen": {
            day: values[getattr(state, field)]
            for day, field in (
                (0, "canteen_monday"),
                (1, "canteen_tuesday"),
                (3, "canteen_thursday"),
                (4, "canteen_friday"),
            )
        },
    }
    result = api(
        "PUT" if state.student_id else "POST",
        "/students/" + state.student_id if state.student_id else "/students",
        body,
    )
    state.student_id = result["id"]
    refresh_students(state)
    if state.selected_year:
        load_detail(state)
    notify(state, "success", "Données scolaires enregistrées.")


@guarded
def edit_cell(state: State, var_name: str, payload: dict):
    editable = {
        "rankings": {"rang"},
        "overrides": {"valeur"},
        "periods": {"debut", "fin"},
        "activities": {"nom", "duree"},
    }
    column = payload["col"]
    if column not in editable.get(var_name, set()):
        raise ValueError("Cette colonne n’est pas modifiable.")
    if var_name in ("rankings", "overrides") and not state.is_active:
        raise ValueError("Cette année est en consultation uniquement.")
    if var_name in ("periods", "activities") and not state.configurable:
        raise ValueError(
            "La configuration de cette année est en consultation uniquement."
        )
    data = getattr(state, var_name)
    updated = {name: list(data[name]) for name in editable_data_names(var_name)}
    updated[column][int(payload["index"])] = payload["value"]
    setattr(state, var_name, updated)


def editable_data_names(var_name: str) -> list[str]:
    return {
        "rankings": ["id", "activite", "rang"],
        "overrides": ["periode", "jour", "valeur", "base", "effective"],
        "periods": ["id", "debut", "fin"],
        "activities": ["id", "nom", "duree"],
    }[var_name]


@guarded
def save_answers(state: State):
    if not state.student_id or not state.is_active:
        raise ValueError("Sélectionnez un élève de l’année active.")
    body = {
        "expected_version": state.answer_version,
        "activity_ranks": {
            row["id"]: int(row["rang"])
            for row in rows(state.rankings, ["id", "rang"])
            if str(row["rang"]).strip()
        },
        "availability": [
            {
                "period_id": int(row["periode"]),
                "weekday": int(row["jour"]),
                "value": {"heritage": None, "oui": True, "non": False}[row["valeur"]],
            }
            for row in rows(state.overrides, ["periode", "jour", "valeur"])
        ],
    }
    api(
        "PUT", f"/students/{state.student_id}/years/{state.selected_year}/answers", body
    )
    load_detail(state)
    notify(state, "success", "Réponses enregistrées.")


@guarded
def create_year(state: State):
    year = int(state.new_year)
    api("POST", f"/years/{year}")
    initialize(state)
    state.selected_year = str(year)
    refresh_year(state)
    state.new_year = ""


@guarded
def activate(state: State):
    if not state.confirm_activate:
        raise ValueError(
            "Confirmez le changement d’année active ; les autres liens seront suspendus."
        )
    api("POST", f"/years/{state.selected_year}/activate")
    initialize(state)
    notify(state, "success", "Année activée.")


@guarded
def toggle_editing(state: State):
    api(
        "PUT",
        f"/years/{state.selected_year}/editing",
        {"enabled": bool(state.editing_enabled)},
    )
    notify(state, "success", "Accès des parents mis à jour.")


@guarded
def add_period(state: State):
    data = rows(state.periods, ["id", "debut", "fin"])
    data.append({"id": len(data) + 1, "debut": "", "fin": ""})
    state.periods = columns(data, ["id", "debut", "fin"])


@guarded
def remove_period(state: State):
    data = rows(state.periods, ["id", "debut", "fin"])
    if not data:
        raise ValueError("Aucune période à retirer.")
    state.periods = columns(data[:-1], ["id", "debut", "fin"])


@guarded
def add_activity(state: State):
    data = rows(state.activities, ["id", "nom", "duree"])
    data.append({"id": "", "nom": "Nouvelle activité", "duree": 60})
    state.activities = columns(data, ["id", "nom", "duree"])


@guarded
def remove_activity(state: State, var_name: str, payload: dict):
    data = rows(state.activities, ["id", "nom", "duree"])
    del data[int(payload["index"])]
    state.activities = columns(data, ["id", "nom", "duree"])


@guarded
def save_configuration(state: State):
    body = {
        "expected_version": state.configuration_version,
        "periods": [
            {"id": int(row["id"]), "debut": row["debut"], "fin": row["fin"]}
            for row in rows(state.periods, ["id", "debut", "fin"])
        ],
        "activities": [
            {"id": row["id"], "nom": row["nom"], "duree": int(row["duree"])}
            for row in rows(state.activities, ["id", "nom", "duree"])
        ],
    }
    api("PUT", f"/years/{state.selected_year}", body)
    refresh_year(state)
    notify(state, "success", "Configuration enregistrée.")


@guarded
def generate_link(state: State):
    if not state.student_id or not state.confirm_link:
        raise ValueError(
            "Sélectionnez un élève et confirmez le remplacement de son lien."
        )
    result = api(
        "POST", f"/students/{state.student_id}/years/{state.selected_year}/link"
    )
    base = os.environ.get("PERISCOOL_FORM_ORIGIN", "http://127.0.0.1:8000").rstrip("/")
    state.private_link = base + result["path"]
    state.confirm_link = False


@guarded
def revoke_link(state: State):
    api("DELETE", f"/students/{state.student_id}/years/{state.selected_year}/link")
    state.private_link = ""
    notify(state, "success", "Lien révoqué.")


@guarded
def deletion_preview(state: State):
    ids = [state.students["id"][index] for index in state.selection]
    result = api("POST", "/students/delete/preview", {"ids": ids})
    state.delete_ids, state.delete_ticket, state.delete_snapshot = (
        ids,
        result["ticket"],
        result["snapshot"],
    )
    state.delete_message = (
        f"Suppression définitive, toutes années confondues : {result['impact']}."
    )
    state.confirm_delete = False


@guarded
def deletion_confirm(state: State):
    if not state.confirm_delete or not state.delete_ticket:
        raise ValueError("Vérifiez l’impact et confirmez la suppression définitive.")
    api(
        "POST",
        "/students/delete/confirm",
        {
            "ids": list(state.delete_ids),
            "snapshot": state.delete_snapshot,
            "ticket": state.delete_ticket,
        },
    )
    new_student(state)
    refresh_students(state)
    state.confirm_delete = False
    notify(state, "success", "Élèves et données associées supprimés.")


def build_page():
    with tgb.Page(frame=MODULE_FRAME) as page:
        tgb.text("# Périscool — Administration", mode="md")
        tgb.text("Année active : {active_year}")
        tgb.text("[Déconnexion](/logout)", mode="md")
        with tgb.layout(columns="1 4"):
            with tgb.part():
                tgb.selector(
                    value="{selected_year}",
                    lov="{years}",
                    dropdown=False,
                    on_change=on_year,
                )
                tgb.input(value="{new_year}", label="Nouvelle année (ex. 2026)", change_delay=0)
                tgb.button("Créer une année", on_action=create_year)
                tgb.toggle(value="{confirm_activate}", label="Confirmer l’activation")
                tgb.button("Activer l’année sélectionnée", on_action=activate)
            with tgb.part():
                with tgb.expandable(title="Élèves", expanded=True):
                    tgb.input(
                        value="{search}",
                        label="Rechercher prénom / nom",
                        on_change=on_filter,
                        change_delay=0,
                    )
                    tgb.selector(
                        value="{school_class}",
                        lov="{classes}",
                        dropdown=True,
                        label="Classe",
                        on_change=on_filter,
                    )
                    tgb.text(
                        "Cliquez sur un élève pour le sélectionner ; cliquez à nouveau pour le désélectionner."
                    )
                    tgb.table(
                        data="{students}",
                        rebuild=True,
                        columns={"prenom": {"title": "Prénom"}, "nom": {"title": "Nom"}, "classe": {"title": "Classe"}},
                        editable=False,
                        selected="{selection}",
                        on_action=select_student,
                        show_all=True,
                    )
                    tgb.button("Ouvrir l’élève sélectionné", on_action=open_student)
                    tgb.button("Ajouter un élève", on_action=new_student)
                    tgb.button("Actualiser la liste", on_action=on_filter)
                    tgb.text("{school_imports}", mode="md")
                    tgb.text("{exports}", mode="md")
                    with tgb.expandable(title="Suppression définitive", expanded=False):
                        tgb.button(
                            "Vérifier l’impact de la suppression",
                            on_action=deletion_preview,
                        )
                        tgb.text("{delete_message}")
                        tgb.toggle(
                            value="{confirm_delete}",
                            label="Confirmer la suppression dans toutes les années",
                        )
                        tgb.button(
                            "Supprimer définitivement", on_action=deletion_confirm
                        )
                with tgb.expandable(
                    title="Données scolaires de l’élève", expanded=True
                ):
                    tgb.input(value="{first_name}", label="Prénom", change_delay=0)
                    tgb.input(value="{last_name}", label="Nom", change_delay=0)
                    tgb.input(value="{student_class}", label="Classe", change_delay=0)
                    with tgb.layout(columns="1 1 1 1"):
                        tgb.selector(
                            value="{canteen_monday}",
                            lov=baseline_options,
                            label="Lundi",
                            dropdown=True,
                        )
                        tgb.selector(
                            value="{canteen_tuesday}",
                            lov=baseline_options,
                            label="Mardi",
                            dropdown=True,
                        )
                        tgb.selector(
                            value="{canteen_thursday}",
                            lov=baseline_options,
                            label="Jeudi",
                            dropdown=True,
                        )
                        tgb.selector(
                            value="{canteen_friday}",
                            lov=baseline_options,
                            label="Vendredi",
                            dropdown=True,
                        )
                    tgb.button(
                        "Enregistrer les données scolaires", on_action=save_school_data
                    )
                with tgb.expandable(title="Réponses — options avancées", expanded=False):
                    tgb.text(
                        "Rangs : entiers uniques à partir de 1 ; vide = activité non souhaitée."
                    )
                    tgb.table(
                        data="{rankings}",
                        rebuild=True,
                        columns={"activite": {"title": "Activité", "editable": False}, "rang": {"title": "Rang"}},
                        editable="{is_active}",
                        on_edit=edit_cell,
                        show_all=True,
                    )
                    tgb.text(
                        "Jours : 0=lundi, 1=mardi, 3=jeudi, 4=vendredi. Valeur : heritage / oui / non."
                    )
                    tgb.table(
                        data="{overrides}",
                        rebuild=True,
                        columns={"periode": {"title": "Période", "editable": False}, "jour": {"title": "Jour (0/1/3/4)", "editable": False}, "valeur": {"title": "Dérogation"}, "base": {"title": "Cantine", "editable": False}, "effective": {"title": "Disponibilité", "editable": False}},
                        editable="{is_active}",
                        on_edit=edit_cell,
                        show_all=True,
                    )
                    tgb.button(
                        "Enregistrer les réponses",
                        on_action=save_answers,
                        active="{is_active}",
                    )
                    tgb.text("{advanced_imports}", mode="md")
                with tgb.expandable(title="Lien privé — année active", expanded=False):
                    tgb.toggle(
                        value="{confirm_link}",
                        label="Confirmer le remplacement de l’ancien lien",
                    )
                    tgb.button(
                        "Créer / remplacer le lien",
                        on_action=generate_link,
                        active="{is_active}",
                    )
                    tgb.button(
                        "Révoquer le lien", on_action=revoke_link, active="{is_active}"
                    )
                    tgb.text("{private_link}")
                with tgb.expandable(title="Configuration de l’année", expanded=False):
                    tgb.text(
                        "Créer l’année, définir périodes et activités, puis l’activer. Les années passées restent consultables."
                    )
                    tgb.table(
                        data="{periods}", editable="{configurable}", on_edit=edit_cell,
                        rebuild=True,
                        columns={"id": {"title": "Période", "editable": False}, "debut": {"title": "Début (AAAA-MM-JJ)"}, "fin": {"title": "Fin (AAAA-MM-JJ)"}},
                        show_all=True,
                    )
                    tgb.button(
                        "Ajouter une période",
                        on_action=add_period,
                        active="{configurable}",
                    )
                    tgb.button(
                        "Retirer la dernière période",
                        on_action=remove_period,
                        active="{configurable}",
                    )
                    tgb.table(
                        data="{activities}",
                        rebuild=True,
                        columns={"nom": {"title": "Activité"}, "duree": {"title": "Durée (minutes)"}},
                        editable="{configurable}",
                        on_edit=edit_cell,
                        on_delete=remove_activity,
                        show_all=True,
                    )
                    tgb.button(
                        "Ajouter une activité",
                        on_action=add_activity,
                        active="{configurable}",
                    )
                    tgb.button(
                        "Enregistrer la configuration",
                        on_action=save_configuration,
                        active="{configurable}",
                    )
                    tgb.toggle(
                        value="{editing_enabled}",
                        label="Saisie des parents autorisée",
                        active="{is_active}",
                    )
                    tgb.button(
                        "Enregistrer l’accès des parents",
                        on_action=toggle_editing,
                        active="{is_active}",
                    )
    return page


def create_gui(client: httpx.Client):
    origin = os.environ.get("PERISCOOL_COCKPIT_ORIGIN", "http://127.0.0.1:5000")
    flask = transport_from_environment(client)
    gui = AuthenticatedGui(build_page(), flask=flask)
    # Taipy otherwise binds factory locals instead of the module's state defaults.
    gui._set_frame(MODULE_FRAME)
    gui.api_client = client
    gui.origin = origin
    gui.on_init = on_init
    return gui


def main():
    with httpx.Client(
        base_url=os.environ.get("PERISCOOL_API_URL", "http://127.0.0.1:8000"),
        timeout=30,
    ) as client:
        gui = create_gui(client)
        origin = os.environ.get("PERISCOOL_COCKPIT_ORIGIN", "http://127.0.0.1:5000")
        gui.run(
            host="127.0.0.1",
            port=5000,
            use_reloader=False,
            single_client=False,
            title="Périscool",
            state_retention_period=60,
            cors=False,
            socketio={"cors_allowed_origins": [origin]},
        )


if __name__ == "__main__":
    main()
