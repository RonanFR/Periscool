def main() -> None:
    import argparse
    from getpass import getpass

    from periscool.db.session import create_db_engine, create_session_factory
    from periscool.services.admin_auth import provision_account

    parser = argparse.ArgumentParser(description="Administration Périscool")
    commands = parser.add_subparsers(dest="command", required=True)
    account = commands.add_parser(
        "admin-account", help="Créer, réinitialiser ou désactiver un compte"
    )
    account.add_argument("username")
    account.add_argument("--disable", action="store_true")
    args = parser.parse_args()
    password = None
    if not args.disable:
        password = getpass("Mot de passe (12 caractères minimum) : ")
        if password != getpass("Confirmer le mot de passe : "):
            parser.error("Les mots de passe diffèrent.")
    engine = create_db_engine()
    try:
        with create_session_factory(engine).begin() as session:
            provision_account(session, args.username, password, disable=args.disable)
    except ValueError as error:
        parser.error(str(error))
    finally:
        engine.dispose()
    print("Compte mis à jour ; les sessions précédentes ont été révoquées.")
