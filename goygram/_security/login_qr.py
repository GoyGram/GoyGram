from __future__ import annotations
from goygram._security.payload import field

import asyncio
import base64
import sys
from pathlib import Path
from typing import Any, cast
from goygram.dc_fetcher import get_dynamic_dc_config, pick_reachable_dc_async
from goygram.errors import GoyGramError
from goygram._security.vault import extract_auth_blob
from goygram._security.login_cli import LoginQR, ask_non_empty, console, is_interactive
from goygram._security.login_rpc import (
    current_dc_id,
    extract_error,
    extract_user,
    mt_req_with_migrate,
    store_session_payload,
)


def _render_login_token(token: bytes, qr_lines_printed: int) -> int:
    b64_token = base64.urlsafe_b64encode(token).decode().rstrip("=")
    url = f"tg://login?token={b64_token}"

    try:
        import io

        qr = cast(LoginQR, __import__("qrcode").QRCode())
        qr.add_data(url)

        f = io.StringIO()
        qr.print_ascii(out=f)
        qr_output = f.getvalue()
        qr_height = qr_output.count("\n")

        if is_interactive() and qr_lines_printed > 0:
            sys.stdout.write(f"\033[{qr_lines_printed}A\033[J")
            sys.stdout.flush()

        sys.stdout.write(qr_output)
        sys.stdout.flush()
        qr_lines_printed = qr_height
    except Exception as exc:
        if isinstance(exc, ImportError):
            print("Install goygram[login] to display a QR code in the terminal.")
        if is_interactive():
            console().print(f"[bold yellow]Open this link in Telegram to log in: {url}[/bold yellow]")
        else:
            print(f"Open this link in Telegram to log in: {url}")

    return qr_lines_printed


async def mt_qr_auth_flow(
    app: Any, vault: Path | None, session_name: str, api_id: int, api_hash: str
) -> dict[str, str] | None:
    if is_interactive():
        console().print("[bold green]Starting QR code login flow...[/bold green]")
    else:
        print("Starting QR code login flow...")
    qr_lines_printed = 0
    while True:
        try:
            res = await mt_req_with_migrate(
                app, "auth_export_login_token", api_id=api_id, api_hash=api_hash, except_ids=[]
            )
        except Exception as e:
            if is_interactive():
                console().print(f"[bold red]Failed to export login token: {e}[/bold red]")
            else:
                print(f"Failed to export login token: {e}")
            return None

        if not res.get("ok"):
            if is_interactive():
                console().print(f"[bold red]Error: {res}[/bold red]")
            else:
                print(f"Error: {res}")
            return None

        res_type = res.get("type")
        if res_type == "loginToken":
            qr_lines_printed = _render_login_token(res["token"], qr_lines_printed)

            if is_interactive():
                sys.stdout.write("\033[36mWaiting for scan... (or expiration)\033[0m\r")
                sys.stdout.flush()
            else:
                print("Waiting for scan... (or expiration)")
            import time

            expires = res.get("expires", int(time.time()) + 30)

            app.mt.qr_update_ev.clear()

            while time.time() < expires:
                try:
                    await asyncio.wait_for(app.mt.qr_update_ev.wait(), timeout=expires - time.time())
                except asyncio.TimeoutError:
                    break

                app.mt.qr_update_ev.clear()
                try:
                    poll_res = await mt_req_with_migrate(
                        app, "auth_export_login_token", api_id=api_id, api_hash=api_hash, except_ids=[]
                    )
                except GoyGramError as e:
                    poll_err = str(e)
                    if "SESSION_PASSWORD_NEEDED" in poll_err:
                        if is_interactive() and qr_lines_printed > 0:
                            sys.stdout.write("\n")
                        while True:
                            pwd = await ask_non_empty("2FA password: ", is_password=True)
                            try:
                                check = await mt_req_with_migrate(
                                    app, "auth_check_password", password=pwd, api_id=api_id, api_hash=api_hash
                                )
                            except GoyGramError as e2:
                                if is_interactive():
                                    console().print(f"[bold red]2FA error: {e2}[/bold red]")
                                else:
                                    print(f"2FA error: {e2}")
                                continue
                            except Exception as e2:
                                if is_interactive():
                                    console().print(f"[bold red]auth.checkPassword failed: {e2}[/bold red]")
                                else:
                                    print(f"auth.checkPassword failed: {e2}")
                                continue
                            check_err = extract_error(check) or ""
                            if check_err:
                                if is_interactive():
                                    console().print(f"[bold red]2FA error: {check_err}[/bold red]")
                                else:
                                    print(f"2FA error: {check_err}")
                                continue
                            poll_res = check
                            poll_res["type"] = "loginTokenSuccess"
                            break
                    else:
                        if is_interactive():
                            console().print(f"[bold red]QR poll error: {poll_err}[/bold red]")
                        continue

                if poll_res.get("type") == "loginTokenSuccess":
                    final = poll_res
                    user = extract_user(final)
                    auth_blob = extract_auth_blob(final)
                    if auth_blob is None and getattr(app, "mt", None) is not None:
                        auth_blob = getattr(app.mt, "auth_key", None)
                    if user and auth_blob:
                        if is_interactive() and qr_lines_printed > 0:
                            sys.stdout.write("\n")
                        payload = {
                            "phone": user.get("phone", ""),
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
                        return {"source": "qr"}
                    else:
                        if is_interactive() and qr_lines_printed > 0:
                            sys.stdout.write("\n")
                        if is_interactive():
                            console().print(
                                f"[bold red]Failed to extract session details from final: {final}[/bold red]"
                            )
                        else:
                            print(f"Failed to extract session details from final: {final}")
                        return None
                elif poll_res.get("type") == "loginTokenMigrateTo":
                    dc_id = poll_res["dc_id"]
                    token_m = poll_res["token"]
                    dc_map = get_dynamic_dc_config()
                    endpoint = await pick_reachable_dc_async(dc_map, preferred_dc=dc_id)
                    await app.mt.close()
                    app.mt.stop_ev.clear()
                    app.mt.host = endpoint.host
                    app.mt.port = endpoint.port
                    app.mt._preferred_dc = dc_id
                    app.mt.auth_key = None
                    app.mt.seq = 0
                    app.mt._init_done = False
                    import secrets as _sec

                    app.mt.session_id = _sec.token_bytes(8)
                    await app.mt.boot()
                    await app.mt.ensure_auth_key()

                    mig_res: dict[str, Any] = {}
                    try:
                        mig_res = await mt_req_with_migrate(
                            app, "auth_import_login_token", token=token_m, api_id=api_id
                        )
                    except GoyGramError as e:
                        mig_err = str(e)
                    else:
                        mig_err = extract_error(mig_res) or ""
                    if "SESSION_PASSWORD_NEEDED" in mig_err:
                        if is_interactive() and qr_lines_printed > 0:
                            sys.stdout.write("\n")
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
                            mig_res = check
                            mig_res["type"] = "loginTokenSuccess"
                            break

                    final = mig_res
                    user = extract_user(final)
                    if user is None:
                        continue
                    auth_blob = extract_auth_blob(final)
                    if auth_blob is None and getattr(app, "mt", None) is not None:
                        auth_blob = getattr(app.mt, "auth_key", None)
                    if auth_blob is None:
                        continue
                    if is_interactive() and qr_lines_printed > 0:
                        sys.stdout.write("\n")
                    payload = {
                        "phone": user.get("phone", ""),
                        "user": user,
                        "auth_key": auth_blob.hex(),
                        "server_salt": app.mt.server_salt.hex(),
                        "dc": dc_id,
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
                    return {"source": "qr"}

            if is_interactive():
                pass
            else:
                print("Token expired. Regenerating...")
            continue
        elif res_type == "loginTokenSuccess":
            pass

        break
