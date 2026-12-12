from __future__ import annotations

import asyncio
import getpass
import re
import sys
import time
from functools import partial
from collections.abc import Callable
from typing import Any, Protocol, TextIO, TypeVar, cast

T = TypeVar("T")


async def to_thread(function: Callable[..., T], *args: Any) -> T:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, partial(function, *args))


class _TerminalConsole(Protocol):
    def input(self, prompt: str) -> str: ...
    def print(self, *objects: object) -> None: ...


class LoginQR(Protocol):
    def add_data(self, data: str) -> None: ...
    def print_ascii(self, *, out: TextIO) -> None: ...


def console() -> _TerminalConsole:
    return cast(_TerminalConsole, __import__("rich.console", fromlist=["Console"]).Console())


def is_interactive() -> bool:
    if not (sys.stdout.isatty() and sys.stdin.isatty()):
        return False
    try:
        __import__("termios")
        __import__("tty")
        __import__("rich.console")
        return True
    except ImportError:
        return False


def rich_menu_sync(title: str, options: list[str]) -> int:
    sys.stdout.write(f"\n\033[1m\033[36m? {title}\033[0m\n")
    sys.stdout.flush()

    selected = 0
    import termios
    import tty

    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setraw(sys.stdin.fileno())
        while True:
            sys.stdout.write("\r\033[2K")
            for i, opt in enumerate(options):
                if i == selected:
                    sys.stdout.write(f"\033[32m\033[1m> {opt}\033[0m  ")
                else:
                    sys.stdout.write(f"  {opt}  ")
            sys.stdout.flush()

            ch = sys.stdin.read(1)
            if ch == "\r" or ch == "\n":
                sys.stdout.write("\n\r")
                break
            elif ch == "\x03":
                sys.stdout.write("\n\r")
                raise KeyboardInterrupt
            elif ch == "\x1b":
                next_ch = sys.stdin.read(2)
                if next_ch == "[C" or next_ch == "[B":
                    selected = (selected + 1) % len(options)
                elif next_ch == "[D" or next_ch == "[A":
                    selected = (selected - 1) % len(options)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
    return selected


def _rich_password_input_sync(prompt_text: str) -> str:
    sys.stdout.write(f"\r\033[1m\033[36m? \033[0m{prompt_text}")
    sys.stdout.flush()

    pwd: list[str] = []
    import termios
    import tty

    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setraw(sys.stdin.fileno())
        while True:
            ch = sys.stdin.read(1)
            if ch == "\r" or ch == "\n":
                sys.stdout.write("\n\r")
                break
            elif ch == "\x03":
                sys.stdout.write("\n\r")
                raise KeyboardInterrupt
            elif ch in ("\x08", "\x7f"):
                if pwd:
                    pwd.pop()
                    sys.stdout.write(f"\r\033[K\033[1m\033[36m? \033[0m{prompt_text}")
                    sys.stdout.write("*" * len(pwd))
                    sys.stdout.flush()
            elif ch.isprintable():
                pwd.append(ch)
                sys.stdout.write(ch)
                sys.stdout.flush()
                time.sleep(0.1)
                sys.stdout.write("\b*")
                sys.stdout.flush()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
    return "".join(pwd)


async def ask_non_empty(prompt: str, is_password: bool = False) -> str:
    while True:
        try:
            if is_interactive():
                if is_password:
                    val = await to_thread(_rich_password_input_sync, prompt)
                else:
                    val = await to_thread(console().input, f"[bold cyan]? [/bold cyan]{prompt}")
            else:
                if is_password:
                    val = await to_thread(getpass.getpass, prompt)
                else:
                    val = await to_thread(input, prompt)
        except EOFError:
            raise RuntimeError("Interactive input is not available (stdin closed/EOF). Cannot proceed with login.")
        val = val.strip()
        if val:
            return val
        if is_interactive():
            console().print("[bold red]Input cannot be empty[/bold red]")
        else:
            print("Input cannot be empty")


def normalize_phone(raw: str) -> str:
    val = raw.strip()
    compact = re.sub(r"[^\d+]", "", val)
    if compact.count("+") > 1:
        raise ValueError("phone must contain only one '+' prefix")
    if "+" in compact and not compact.startswith("+"):
        raise ValueError("phone '+' is only allowed at the beginning")
    digits = "".join(ch for ch in compact if ch.isdigit())
    if not digits:
        raise ValueError("phone number must contain digits")
    if compact.startswith("+"):
        if len(digits) < 8 or len(digits) > 15:
            raise ValueError("international phone length must be 8-15 digits")
        return f"+{digits}"
    if len(digits) == 11 and digits.startswith("8"):
        return f"+7{digits[1:]}"
    if len(digits) == 10:
        return f"+1{digits}"
    if len(digits) == 11 and digits.startswith("1"):
        return f"+{digits}"
    if len(digits) < 8 or len(digits) > 15:
        raise ValueError("phone length must be 8-15 digits")
    return f"+{digits}"
