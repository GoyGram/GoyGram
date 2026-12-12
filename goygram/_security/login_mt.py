from __future__ import annotations
from goygram._security.payload import field

from pathlib import Path
from typing import Any
from goygram.errors import GoyGramError
from goygram._security.vault import extension, extract_auth_blob
from goygram._security.login_cli import (
    ask_non_empty,
    console,
    is_interactive,
    normalize_phone,
    rich_menu_sync,
    to_thread,
)
from goygram._security.login_rpc import (
    current_dc_id,
    extract_error,
    extract_phone_code_hash,
    extract_user,
    mt_req_with_migrate,
    store_session_payload,
)
from goygram._security.login_qr import mt_qr_auth_flow
from goygram.logging import get_logger

log = get_logger("goygram.security")


async def mt_auth_flow(
    app: Any, vault: Path | None, session_name: str, api_id: int | str | None = None, api_hash: str | None = None
) -> dict[str, str] | None:
    if is_interactive():
        console().print("\n[bold magenta]GoyGram Interactive Login[/bold magenta]")
    else:
        print("GoyGram interactive login")

    if api_id is None:
        api_id = await ask_non_empty("Telegram API ID: ")
    if api_hash is None:
        api_hash = await ask_non_empty("Telegram API Hash: ")
    api_id = int(str(api_id).strip())
    api_hash = str(api_hash).strip()

    use_qr = False
    if is_interactive():
        selected = await to_thread(rich_menu_sync, "Choose login method:", ["QR Code Login", "Phone Number Login"])
        use_qr = selected == 0
    else:
        ans = (await to_thread(input, "Use QR code login? [Y/n]: ")).strip().lower()
        use_qr = ans in ("", "y", "yes")

    if use_qr:
        res = await mt_qr_auth_flow(app, vault, session_name, api_id, api_hash)
        if res:
            return res
    phone_retries = 0
    max_phone_retries = 5
    while phone_retries < max_phone_retries:
        raw_phone = await ask_non_empty("Phone number (e.g. +1234567890): ")
        try:
            phone = normalize_phone(raw_phone)
        except ValueError as e:
            if is_interactive():
                console().print(f"[bold red]Invalid phone format: {e}[/bold red]")
            else:
                print(f"Invalid phone format: {e}")
            continue

        if is_interactive():
            console().print(f"[cyan]Requesting Telegram code for {phone}...[/cyan]")
        else:
            print(f"Requesting Telegram code for {phone}...")

        try:
            settings = extension().serialize_constructor("codeSettings", {"flags": 0})
            sent = await mt_req_with_migrate(
                app, "auth_send_code", phone_number=phone, api_id=api_id, api_hash=api_hash, settings=settings
            )
        except Exception as e:
            if is_interactive():
                console().print(f"[bold red]Failed to send code: {e}[/bold red]")
            else:
                print(f"Failed to send code: {e}")
            continue

        err = extract_error(sent)
        if err and "SESSION_PASSWORD_NEEDED" not in err:
            if is_interactive():
                console().print(f"[bold red]auth.sendCode error: {err}[/bold red]")
            else:
                print(f"auth.sendCode error: {err}")
            phone_retries += 1
            continue

        phone_code_hash = extract_phone_code_hash(sent)
        if not phone_code_hash:
            if is_interactive():
                console().print("[bold red]auth.sendCode did not return phone_code_hash[/bold red]")
            else:
                print("auth.sendCode did not return phone_code_hash")
            continue

        if is_interactive():
            console().print("[cyan]Code sent. Enter the code from Telegram/SMS.[/cyan]")
        else:
            print("Code sent. Enter the code from Telegram/SMS.")

        while True:
            code = await ask_non_empty("Code: ")
            final: dict[str, Any] = {}
            try:
                sign = await mt_req_with_migrate(
                    app,
                    "auth_sign_in",
                    phone_number=phone,
                    phone_code=code,
                    phone_code_hash=phone_code_hash,
                    api_id=api_id,
                    api_hash=api_hash,
                )
            except GoyGramError as e:
                sign_err = str(e)
            except Exception as e:
                sign_err = str(e)
            else:
                sign_err = extract_error(sign) or ""
                if not sign_err:
                    final = sign
            if "PHONE_CODE_INVALID" in sign_err or "CODE_INVALID" in sign_err:
                if is_interactive():
                    console().print("[bold red]Invalid code, try again.[/bold red]")
                else:
                    print("Invalid code, try again.")
                continue
            if sign_err and "SESSION_PASSWORD_NEEDED" not in sign_err:
                if is_interactive():
                    console().print(f"[bold red]auth.signIn failed: {sign_err}[/bold red]")
                else:
                    print(f"auth.signIn failed: {sign_err}")
                continue
            if "SESSION_PASSWORD_NEEDED" in sign_err:
                while True:
                    pwd = await ask_non_empty("2FA password: ", is_password=True)
                    try:
                        check = await mt_req_with_migrate(
                            app, "auth_check_password", password=pwd, api_id=api_id, api_hash=api_hash
                        )
                    except Exception as e:
                        if is_interactive():
                            console().print(f"[bold red]auth.checkPassword failed: {e}[/bold red]")
                        else:
                            print(f"auth.checkPassword failed: {e}")
                        continue
                    check_err = extract_error(check) or ""
                    if check_err:
                        if is_interactive():
                            console().print(f"[bold red]2FA error: {check_err}[/bold red]")
                        else:
                            print(f"2FA error: {check_err}")
                        continue
                    final = check
                    break

            user = extract_user(final)
            auth_blob = extract_auth_blob(final)
            if auth_blob is None and getattr(app, "mt", None) is not None:
                auth_blob = getattr(app.mt, "auth_key", None)
            if user is None or auth_blob is None:
                if is_interactive():
                    console().print("[bold red]Authorization did not return finalized user/session data[/bold red]")
                else:
                    print("Authorization did not return finalized user/session data")
                continue

            payload = {
                "phone": phone,
                "user": user,
                "auth_key": auth_blob.hex(),
                "server_salt": app.mt.server_salt.hex(),
                "dc": field(final, "dc_id", "dc") or current_dc_id(app),
                "api_id": api_id,
                "api_hash": api_hash,
            }
            destination = await store_session_payload(app, vault, payload, session_name)
            uid = user.get("id", 0)
            if uid and uid != 0:
                app.self_id = uid
                app.mt.self_id = uid
            if is_interactive():
                console().print(f"[bold green]Success! Session {destination}[/bold green]")
            else:
                print(f"Success! Session {destination}")
            log.info("Interactive login completed and session %s.", destination)
            return {"source": "interactive"}


async def mt_bot_auth_flow(
    app: Any, vault: Path | None, session_name: str, api_id: int, api_hash: str, bot_token: str
) -> dict[str, str] | None:
    if is_interactive():
        console().print("[bold magenta]GoyGram Bot Authorization (MTProto)[/bold magenta]")
    else:
        print("GoyGram bot authorization via MTProto (auth.importBotAuthorization)")
    try:
        res = await mt_req_with_migrate(
            app,
            "auth.importBotAuthorization",
            flags=0,
            api_id=api_id,
            api_hash=api_hash,
            bot_auth_token=bot_token,
        )
    except Exception as exc:
        if is_interactive():
            console().print(f"[bold red]auth.importBotAuthorization failed: {exc}[/bold red]")
        else:
            print(f"auth.importBotAuthorization failed: {exc}")
        return None
    err = extract_error(res) or ""
    if err:
        if is_interactive():
            console().print(f"[bold red]auth.importBotAuthorization error: {err}[/bold red]")
        else:
            print(f"auth.importBotAuthorization error: {err}")
        return None
    user = extract_user(res)
    auth_blob = extract_auth_blob(res)
    if auth_blob is None and getattr(app, "mt", None) is not None:
        auth_blob = getattr(app.mt, "auth_key", None)
    if user is None or auth_blob is None:
        if is_interactive():
            console().print("[bold red]Bot authorization did not return user/session data[/bold red]")
        else:
            print("Bot authorization did not return user/session data")
        return None
    uid = user.get("id", 0)
    payload = {
        "user": user,
        "self_id": uid,
        "auth_key": auth_blob.hex(),
        "server_salt": app.mt.server_salt.hex(),
        "dc": current_dc_id(app),
        "api_id": api_id,
        "api_hash": api_hash,
        "bot_token": bot_token,
        "is_bot": True,
    }
    destination = await store_session_payload(app, vault, payload, session_name)
    target_session = getattr(app, "session", None)
    if getattr(app, "mt", None) is not None:
        if target_session is not None:
            app.mt.session = target_session
        app.mt.api_id = api_id
        app.mt.api_hash = api_hash
        app.mt.bot_token = bot_token
    if uid and uid != 0:
        app.self_id = uid
        app.mt.self_id = uid
    if is_interactive():
        console().print(f"[bold green]Bot session {destination}[/bold green]")
    else:
        print(f"Bot session {destination}")
    log.info("Bot MTProto authorization completed and session %s.", destination)
    return {"source": "bot_mtproto"}
