from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from goygram._client_core import AppCfg as AppCfg, AppCore as AppCore, BotCfg as BotCfg, MtCfg as MtCfg
from goygram._client_core import CbFn, Fn, InlineFn, MemFn, PollFn
from goygram._client_iterators import (
    _DialogIter as _DialogIter,
    _HistoryIter as _HistoryIter,
    _SearchIter as _SearchIter,
)
from goygram.dc_fetcher import get_dynamic_dc_config, pick_reachable_dc
from goygram.logging import get_logger

if TYPE_CHECKING:
    from goygram.core.fsm import AsyncStorage
    from goygram.filters import FilterLike


class GoyGram:
    """Telegram client with Bot API, MTProto, and explicit transport routing."""

    def __init__(
        self,
        bot_token: str | None = None,
        mt_host: str | None = None,
        mt_port: int | None = None,
        mt_key: bytes | None = None,
        mt_iv: bytes | None = None,
        bot_timeout: int = 25,
        bot_base: str = "https://api.telegram.org",
        bus_max: int = 0,
        api_id: int | str | None = None,
        api_hash: str | None = None,
        session_name: str = "default",
        session: Any | None = None,
        default_transport: str = "auto",
        proxy: str | None = None,
        app_name: str | None = None,
        app_version: str | None = None,
        device_model: str | None = None,
        system_version: str | None = None,
        system_lang_code: str = "en",
        lang_pack: str = "",
        lang_code: str = "en",
        fsm_backend: Any | None = None,
        fsm_on_change: Callable[[list[dict[str, Any]]], Any] | None = None,
        webhook_url: str | None = None,
        webhook_host: str = "127.0.0.1",
        webhook_port: int = 8080,
        webhook_path: str = "/telegram/webhook",
        webhook_secret_token: str | None = None,
        webhook_max_body: int = 1024 * 1024,
        webhook_drop_pending_updates: bool = False,
        bot_offset_path: str | None = None,
        intake: str = "auto",
        *,
        bot_trust_env: bool = True,
        webhook_delete_on_close: bool = False,
        dev_validate: bool = False,
        offline_schema: bool = False,
        fsm_storage: AsyncStorage | None = None,
        dispatch_workers: int = 1,
        dispatch_max_pending: int = 0,
    ) -> None:
        if webhook_url is not None and bot_token is None:
            raise ValueError("webhook_url requires bot_token")
        bot = (
            BotCfg(
                token=bot_token,
                timeout=bot_timeout,
                base=bot_base,
                webhook_url=webhook_url,
                webhook_host=webhook_host,
                webhook_port=webhook_port,
                webhook_path=webhook_path,
                webhook_secret_token=webhook_secret_token,
                webhook_max_body=webhook_max_body,
                webhook_drop_pending_updates=webhook_drop_pending_updates,
                webhook_delete_on_close=webhook_delete_on_close,
                offset_path=bot_offset_path,
                trust_env=bot_trust_env,
                dev_validate=dev_validate,
            )
            if bot_token is not None
            else None
        )
        log = get_logger("goygram.dc")
        resolved_host = mt_host
        resolved_port = mt_port

        if resolved_host is None and (bot is None or api_id is not None or api_hash is not None):
            try:
                dc_map = get_dynamic_dc_config()
                selected = pick_reachable_dc(dc_map, preferred_dc=2)
                resolved_host, resolved_port = selected.host, selected.port
                log.info("Dynamic DC routing selected dc%s %s:%s", selected.dc_id, selected.host, selected.port)
            except Exception as e:
                log.error("Dynamic DC routing failed: %r", e)
                resolved_host, resolved_port = "149.154.167.91", 443
                log.warning("Using fallback MT endpoint %s:%s", resolved_host, resolved_port)

        mt = (
            MtCfg(host=resolved_host, port=resolved_port, key=mt_key, iv=mt_iv)
            if resolved_host is not None and resolved_port is not None
            else None
        )
        self.core = AppCore(
            AppCfg(bot=bot, mt=mt, bus_max=bus_max),
            api_id=api_id,
            api_hash=api_hash,
            session_name=session_name,
            session=session,
            default_transport=default_transport,
            proxy=proxy,
            app_name=app_name,
            app_version=app_version,
            device_model=device_model,
            system_version=system_version,
            system_lang_code=system_lang_code,
            lang_pack=lang_pack,
            lang_code=lang_code,
            fsm_backend=fsm_backend,
            fsm_on_change=fsm_on_change,
            intake=intake,
            offline_schema=offline_schema,
            fsm_storage=fsm_storage,
            dispatch_workers=dispatch_workers,
            dispatch_max_pending=dispatch_max_pending,
        )

    def on_msg(self, fn: Fn | None = None, filt: FilterLike | None = None, once: bool = False):
        """Register a handler for new messages, optionally filtered or one-shot."""
        return self.core.on_msg(fn, filt=filt, once=once)

    def on_cb(self, fn: CbFn | None = None, *, filt: FilterLike | None = None, once: bool = False):
        """Register a handler for callback queries from inline keyboards."""
        return self.core.on_cb(fn, filt=filt, once=once)

    def on_inline(self, fn: InlineFn | None = None, *, filt: FilterLike | None = None, once: bool = False):
        """Register a handler for inline queries."""
        return self.core.on_inline(fn, filt=filt, once=once)

    def on_cmd(self, *name: str) -> Callable[[Fn], Fn]:
        """Register a message handler for one or more Telegram slash commands."""
        return self.core.on_cmd(*name)

    def on_poll(self, fn: PollFn | None = None, *, filt: FilterLike | None = None, once: bool = False):
        """Register a handler for poll updates and answers."""
        return self.core.on_poll(fn, filt=filt, once=once)

    def on_member(self, fn: MemFn | None = None, *, filt: FilterLike | None = None, once: bool = False):
        """Register a handler for chat membership updates."""
        return self.core.on_member(fn, filt=filt, once=once)

    def on_edit(self, fn: Fn | None = None, filt: FilterLike | None = None, once: bool = False):
        """Register a handler for edited messages."""
        return self.core.on_edit(fn, filt=filt, once=once)

    def on_update(
        self,
        fn: Callable[[object], Awaitable[Any]] | None = None,
        *,
        filt: FilterLike | None = None,
        once: bool = False,
    ):
        """Register a handler that receives the normalized update object."""
        return self.core.on_update(fn, filt=filt, once=once)

    def on_secret_request(self, fn: Fn | None = None, *, filt: FilterLike | None = None, once: bool = False):
        return self.core.on_secret_request(fn, filt=filt, once=once)

    def on_secret_message(self, fn: Fn | None = None, *, filt: FilterLike | None = None, once: bool = False):
        return self.core.on_secret_message(fn, filt=filt, once=once)

    def on_secret_read(self, fn: Fn | None = None, *, filt: FilterLike | None = None, once: bool = False):
        return self.core.on_secret_read(fn, filt=filt, once=once)

    def on_secret_screenshot(
        self,
        fn: Fn | None = None,
        *,
        filt: FilterLike | None = None,
        once: bool = False,
    ):
        return self.core.on_secret_screenshot(fn, filt=filt, once=once)

    def on_secret_update(self, fn: Fn | None = None, *, filt: FilterLike | None = None, once: bool = False):
        return self.core.on_secret_update(fn, filt=filt, once=once)

    def on_call_request(
        self,
        fn: Fn | None = None,
        *,
        filt: FilterLike | None = None,
        once: bool = False,
    ):
        return self.core.on_call_request(fn, filt=filt, once=once)

    def on_call_update(
        self,
        fn: Fn | None = None,
        *,
        filt: FilterLike | None = None,
        once: bool = False,
    ):
        return self.core.on_call_update(fn, filt=filt, once=once)

    def on_group_call_update(
        self,
        fn: Fn | None = None,
        *,
        filt: FilterLike | None = None,
        once: bool = False,
    ):
        return self.core.on_group_call_update(fn, filt=filt, once=once)

    def on_group_call_participant(
        self,
        fn: Fn | None = None,
        *,
        filt: FilterLike | None = None,
        once: bool = False,
    ):
        return self.core.on_group_call_participant(fn, filt=filt, once=once)

    def help(self) -> None:
        """Print available methods for the active Telegram interfaces."""
        self.core.help()

    def __getattr__(self, name: str) -> Any:
        return getattr(self.core, name)

    def __dir__(self) -> list[str]:
        return sorted(set(super().__dir__()) | set(dir(self.core)))

    def stop(self) -> None:
        """Signal the running client to shut down."""
        self.core.stop()

    async def run(self) -> None:
        """Run the client until shutdown, including configured update intake."""
        await self.core.run()
