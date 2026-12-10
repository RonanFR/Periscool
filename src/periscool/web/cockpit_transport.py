import hashlib
import hmac
import os
import secrets
from urllib.parse import urlparse

import httpx
from flask import Flask, abort, g, redirect, render_template_string, request, session
from taipy.gui import Gui
from werkzeug.datastructures import ImmutableMultiDict

from periscool.services.admin_csv import HEADERS, MAX_BYTES

COOKIE = "periscool_admin"
HTML = """<!doctype html><html lang="fr"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{ title }} — Périscool</title>
<style>body{font:16px system-ui;max-width:900px;margin:3rem auto;padding:1rem}
label{display:block;margin:1rem 0}input,button{padding:.6rem}pre{white-space:pre-wrap}
.error{color:#a00}table{border-collapse:collapse}td,th{border:1px solid #aaa;padding:.5rem}</style>
<body><h1>{{ title }}</h1>{% if error %}<p class="error">{{ error }}</p>{% endif %}
{% block content %}{% endblock %}</body></html>"""
LOGIN = HTML.replace(
    "{% block content %}{% endblock %}",
    """
<form method="post"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Compte <input name="username" maxlength="100" required autocomplete="username"></label>
<label>Mot de passe <input type="password" name="password" maxlength="1024" required autocomplete="current-password"></label>
<button>Se connecter</button></form>""",
)
IMPORT = HTML.replace(
    "{% block content %}{% endblock %}",
    """
<p><a href="/">Retour au cockpit</a> · <a href="/download/template/{{ kind }}">Télécharger le modèle</a></p>
<p>Colonnes : {{ headers }}. UTF-8 ; virgule ou point-virgule. Maximum 2 Mio / 10 000 lignes.
Les lignes absentes ne sont jamais supprimées.</p>
{% if preview %}
<h2>Aperçu</h2><pre>{{ preview.counts }}</pre>
{% for warning in preview.warnings %}<p>{{ warning }}</p>{% endfor %}
<details><summary>Élèves concernés</summary>{% for row in preview.affected %}<p>{{ row }}</p>{% endfor %}</details>
<form method="post"><input type="hidden" name="csrf" value="{{ csrf }}">
<input type="hidden" name="text" value="{{ text }}"><input type="hidden" name="snapshot" value="{{ preview.snapshot }}">
<input type="hidden" name="ticket" value="{{ preview.ticket }}"><button name="confirm" value="yes">Confirmer l’import</button></form>
{% else %}
<form method="post" enctype="multipart/form-data"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Fichier CSV <input type="file" name="file" accept=".csv,text/csv" required></label>
<button>Vérifier et afficher l’aperçu</button></form>
{% endif %}""",
)


class ApiError(Exception):
    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


def api(method: str, path: str, body: dict | None = None):
    client: httpx.Client = request.environ["periscool.api"]
    token = request.cookies.get(COOKIE, "")
    try:
        response = client.request(
            method,
            "/api/admin" + path,
            json=body,
            headers={"Authorization": "Bearer " + token} if token else {},
        )
    except httpx.RequestError:
        raise ApiError("Le serveur Périscool est indisponible. Réessayez.", 503)
    if response.is_error:
        detail = response.json().get("detail", "La requête a échoué.")
        raise ApiError(
            detail if isinstance(detail, str) else "Les champs envoyés sont invalides.",
            response.status_code,
        )
    return (
        response.json()
        if response.headers.get("content-type", "").startswith("application/json")
        else response.content
    )


def client_scope(token: str) -> str:
    return hashlib.sha256(("periscool:scope:" + token).encode()).hexdigest()


def check_origin(origin: str | None, expected: str) -> None:
    if origin is not None and origin.rstrip("/") != expected.rstrip("/"):
        abort(403, "Origine non autorisée.")


def verify_client_id(value: str | None, token: str) -> str:
    expected = client_scope(token)
    if value is not None and not isinstance(value, str):
        abort(403, "Session du cockpit invalide.")
    if value and not hmac.compare_digest(value, expected):
        abort(403, "Session du cockpit invalide.")
    return expected


class AuthenticatedGui(Gui):
    """Taipy 4.1 transport adapter: bind scopes to authenticated cookies, never client claims."""

    api_client: httpx.Client
    origin: str

    def _prepare_transport(self):
        request.environ["periscool.api"] = self.api_client
        request.environ["periscool.origin"] = self.origin

    def _manage_message(self, msg_type, message):
        self._prepare_transport()
        if not isinstance(message, dict):
            abort(400)
        check_origin(request.headers.get("Origin"), request.environ["periscool.origin"])
        api("GET", "/me")
        token = request.cookies.get(COOKIE, "")
        if msg_type == "ID":
            # Taipy reuses localStorage IDs, including those from previous logins.
            expected = client_scope(token)
            message = {**message, "payload": expected}
        else:
            expected = verify_client_id(message.get("client_id"), token)
            if not message.get("client_id"):
                abort(403)
        super()._manage_message(msg_type, {**message, "client_id": expected})
        if msg_type == "ID":
            self._send_ws_id(expected)

    def _handle_connect(self):
        self._prepare_transport()
        check_origin(request.headers.get("Origin"), request.environ["periscool.origin"])
        try:
            api("GET", "/me")
        except ApiError:
            raise ConnectionRefusedError("Connectez-vous au cockpit.")
        return super()._handle_connect()


def create_transport(
    client: httpx.Client, *, secret: str, origin: str, secure: bool = True
) -> Flask:
    if len(secret) < 32:
        raise ValueError(
            "PERISCOOL_COCKPIT_SECRET doit contenir au moins 32 caractères."
        )
    parsed = urlparse(origin)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.netloc
        or parsed.path not in ("", "/")
    ):
        raise ValueError("PERISCOOL_COCKPIT_ORIGIN doit être une origine HTTP(S).")
    if not secure and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError(
            "Les cookies non sécurisés sont réservés au développement sur loopback."
        )
    app = Flask(__name__)
    app.secret_key = secret
    app.config.update(
        MAX_CONTENT_LENGTH=MAX_BYTES + 65536,
        SESSION_COOKIE_SECURE=secure,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
    )

    @app.before_request
    def protect():
        request.environ["periscool.api"] = client
        request.environ["periscool.origin"] = origin
        check_origin(request.headers.get("Origin"), origin)
        if request.path == "/login":
            return None
        try:
            api("GET", "/me")
        except ApiError as error:
            if error.status in (401, 403):
                return redirect("/login")
            abort(error.status, str(error))
        token = request.cookies.get(COOKIE, "")
        expected = verify_client_id(request.args.get("client_id"), token)
        request.args = ImmutableMultiDict(
            [
                *(
                    pair
                    for pair in request.args.items(multi=True)
                    if pair[0] != "client_id"
                ),
                ("client_id", expected),
            ]
        )
        g.client_id = expected
        session.setdefault("csrf", secrets.token_urlsafe(32))
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.path.startswith(
            ("/imports/", "/logout")
        ):
            csrf = request.form.get("csrf", "")
            if not hmac.compare_digest(csrf, session.get("csrf", "")) or not csrf:
                abort(403, "Le formulaire a expiré.")
        return None

    @app.after_request
    def headers(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = "frame-ancestors 'self'"
        return response

    @app.route("/login", methods=["GET", "POST"])
    def login():
        session.setdefault("csrf", secrets.token_urlsafe(32))
        error = None
        status = 200
        if request.method == "POST":
            if not request.form.get("csrf") or not hmac.compare_digest(
                request.form["csrf"], session["csrf"]
            ):
                abort(403, "Le formulaire a expiré.")
            try:
                result = api(
                    "POST",
                    "/auth/login",
                    {
                        "username": request.form.get("username", ""),
                        "password": request.form.get("password", ""),
                    },
                )
            except ApiError as failure:
                error, status = str(failure), failure.status
            else:
                old_token = request.cookies.get(COOKIE)
                if old_token:
                    try:
                        api("POST", "/auth/logout")
                    except ApiError as failure:
                        if failure.status not in (401, 403):
                            abort(failure.status, str(failure))
                session.clear()
                session["csrf"] = secrets.token_urlsafe(32)
                response = redirect("/")
                response.set_cookie(
                    COOKIE,
                    result["token"],
                    secure=secure,
                    httponly=True,
                    samesite="Strict",
                    max_age=8 * 3600,
                )
                return response
        return render_template_string(
            LOGIN, title="Connexion", csrf=session["csrf"], error=error
        ), status

    @app.route("/logout", methods=["GET", "POST"])
    def logout():
        if request.method == "GET":
            return render_template_string(
                HTML.replace(
                    "{% block content %}{% endblock %}",
                    """
            <form method="post"><input type="hidden" name="csrf" value="{{ csrf }}"><button>Se déconnecter</button></form>""",
                ),
                title="Déconnexion",
                csrf=session["csrf"],
            )
        api("POST", "/auth/logout")
        session.clear()
        response = redirect("/login")
        response.delete_cookie(COOKIE, secure=secure, httponly=True, samesite="Strict")
        return response

    @app.route("/imports/<kind>/<int:year>", methods=["GET", "POST"])
    def import_file(kind: str, year: int):
        if kind not in HEADERS:
            abort(404)
        preview = None
        text = ""
        error = None
        status = 200
        if request.method == "POST":
            try:
                if request.form.get("confirm") == "yes":
                    body = {
                        "kind": kind,
                        "year": year,
                        "text": request.form.get("text", ""),
                        "snapshot": request.form.get("snapshot", ""),
                        "ticket": request.form.get("ticket", ""),
                    }
                    api("POST", "/imports/confirm", body)
                    return render_template_string(
                        HTML.replace(
                            "{% block content %}{% endblock %}",
                            '<p>Import enregistré.</p><a href="/">Retour au cockpit</a>',
                        ),
                        title="Import enregistré",
                    )
                uploaded = request.files.get("file")
                if uploaded is None:
                    raise ApiError("Sélectionnez un fichier CSV.", 422)
                content = uploaded.read(MAX_BYTES + 1)
                if len(content) > MAX_BYTES:
                    raise ApiError("Le fichier dépasse 2 Mio.", 413)
                try:
                    text = content.decode("utf-8-sig")
                except UnicodeDecodeError:
                    raise ApiError("Le fichier doit être encodé en UTF-8.", 422)
                preview = api(
                    "POST",
                    "/imports/preview",
                    {"kind": kind, "year": year, "text": text},
                )
            except ApiError as failure:
                error, status = str(failure), failure.status
        return render_template_string(
            IMPORT,
            title=f"Import — {kind} — {year}",
            headers=", ".join(HEADERS[kind]),
            kind=kind,
            year=year,
            preview=preview,
            text=text,
            csrf=session["csrf"],
            error=error,
        ), status

    @app.get("/download/<kind>/<int:year>")
    def download(kind: str, year: int):
        if kind not in HEADERS:
            abort(404)
        return app.response_class(
            api("GET", f"/exports/{kind}/{year}"),
            mimetype="text/csv",
            headers={
                "Content-Disposition": f'attachment; filename="{kind}-{year}.csv"'
            },
        )

    @app.get("/download/template/<kind>")
    def template(kind: str):
        if kind not in HEADERS:
            abort(404)
        return app.response_class(
            api("GET", f"/templates/{kind}"),
            mimetype="text/csv",
            headers={
                "Content-Disposition": f'attachment; filename="modele-{kind}.csv"'
            },
        )

    @app.errorhandler(ApiError)
    def api_failure(error: ApiError):
        return render_template_string(
            HTML, title="Erreur", error=str(error)
        ), error.status

    return app


def transport_from_environment(client: httpx.Client) -> Flask:
    secret = os.environ.get("PERISCOOL_COCKPIT_SECRET", "")
    origin = os.environ.get("PERISCOOL_COCKPIT_ORIGIN", "http://127.0.0.1:5000")
    return create_transport(
        client, secret=secret, origin=origin, secure=not origin.startswith("http://")
    )
