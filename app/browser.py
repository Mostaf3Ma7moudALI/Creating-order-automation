from __future__ import annotations

import queue
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from .config import Settings
from .errors import AutomationError, BrowserBusyError, BrowserError, SessionNotLoggedIn
from . import shipping, whatsapp


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class BrowserSession:
    """Owns the single persistent Chromium profile used by the tool."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._playwright: Any = None
        self.context: Any = None
        self.headless: bool = settings.browser.headless
        self._open: bool = False

    def is_open(self) -> bool:
        # Plain flag only: Playwright objects may be touched only by the browser worker thread.
        return self._open and self.context is not None

    def launch(self, headless: bool | None = None) -> None:
        if self.is_open():
            return
        from playwright.sync_api import sync_playwright

        self.close()
        self.headless = self.settings.browser.headless if headless is None else bool(headless)
        profile = self.settings.browser_profile_path
        profile.mkdir(parents=True, exist_ok=True)
        try:
            self._playwright = sync_playwright().start()
            self.context = self._playwright.chromium.launch_persistent_context(
                user_data_dir=str(profile),
                headless=self.headless,
                viewport={"width": 1440, "height": 920},
                accept_downloads=False,
                locale="en-US",
                args=["--no-first-run", "--no-default-browser-check"],
            )
            self.context.set_default_timeout(15000)
            self.context.set_default_navigation_timeout(60000)
            self._open = True
        except Exception as exc:
            message = str(exc).splitlines()[0] if str(exc) else exc.__class__.__name__
            self.close()
            raise BrowserError(
                f"Could not start the automation browser ({message}). "
                "If this machine has no display, run the app inside a desktop session with DISPLAY set.",
                detail={"launch_error": message},
            ) from exc

    def close(self) -> None:
        self._open = False
        if self.context is not None:
            try:
                self.context.close()
            except Exception:
                pass
        self.context = None
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:
                pass
        self._playwright = None

    def _pages(self) -> list[Any]:
        if not self.is_open():
            return []
        try:
            return [page for page in self.context.pages if not page.is_closed()]
        except Exception:
            self.close()
            return []

    def existing_page(self, match: str) -> Any | None:
        for page in self._pages():
            try:
                if match in str(page.url):
                    return page
            except Exception:
                continue
        return None

    def page_for(self, kind: str, url: str, match: str, *, activate: bool = False) -> Any:
        self.launch()
        pages = self._pages()
        if not pages and not self.is_open():
            self.launch()
            pages = self._pages()
        for page in pages:
            try:
                if match in str(page.url):
                    if activate:
                        page.bring_to_front()
                    return page
            except Exception:
                continue
        page = None
        for candidate in pages:
            try:
                if str(candidate.url) in {"about:blank", ""}:
                    page = candidate
                    break
            except Exception:
                continue
        if page is None:
            page = self.context.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        if activate:
            try:
                page.bring_to_front()
            except Exception:
                pass
        return page


@dataclass
class _Job:
    fn: Callable[..., Any]
    args: tuple[Any, ...]
    kwargs: dict[str, Any]
    event: threading.Event = field(default_factory=threading.Event)
    result: Any = None
    error: BaseException | None = None


class _WorkerThread(threading.Thread):
    def __init__(self, session: BrowserSession):
        super().__init__(name="rivaf-browser", daemon=True)
        self.session = session
        self.jobs: "queue.Queue[_Job | None]" = queue.Queue()
        self._busy_lock = threading.Lock()
        self._busy = False

    @property
    def busy(self) -> bool:
        with self._busy_lock:
            return self._busy

    def submit(self, job: _Job) -> None:
        self.jobs.put(job)

    def stop(self) -> None:
        self.jobs.put(None)

    def run(self) -> None:
        while True:
            job = self.jobs.get()
            if job is None:
                break
            with self._busy_lock:
                self._busy = True
            try:
                job.result = job.fn(self.session, *job.args, **job.kwargs)
            except BaseException as exc:  # propagate to the waiting HTTP request
                job.error = exc
            finally:
                with self._busy_lock:
                    self._busy = False
                job.event.set()
        try:
            self.session.close()
        except Exception:
            pass


class PlaywrightGateway:
    """Thread-safe gateway that runs all Playwright work in one dedicated thread."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.session = BrowserSession(settings)
        self.worker = _WorkerThread(self.session)
        self.worker.start()
        self._call_lock = threading.Lock()
        self._status_lock = threading.Lock()
        self._status: dict[str, Any] = {
            "whatsapp_logged_in": None,
            "shipping_logged_in": None,
            "last_error": None,
            "last_checked": None,
        }

    def _call(self, fn: Callable[..., Any], *args: Any, timeout: float = 120.0, **kwargs: Any) -> Any:
        if not self._call_lock.acquire(blocking=False):
            raise BrowserBusyError(
                "The browser is still busy with the previous operation. Wait for it to finish and try again."
            )
        try:
            if not self.worker.is_alive():
                raise BrowserError("The browser worker is not running. Restart the app.")
            if self.worker.busy:
                raise BrowserBusyError(
                    "The browser is still busy with the previous operation. Wait for it to finish and try again."
                )
            job = _Job(fn, args, kwargs)
            self.worker.submit(job)
            if not job.event.wait(timeout):
                raise BrowserBusyError(
                    "The browser is still busy with the previous operation. Wait for it to finish and try again."
                )
            if job.error is not None:
                if isinstance(job.error, BrowserError):
                    raise job.error
                if isinstance(job.error, Exception):
                    raise AutomationError(f"Browser operation failed: {job.error}") from job.error
                raise job.error
            return job.result
        finally:
            self._call_lock.release()

    def _set_status(self, **values: Any) -> None:
        with self._status_lock:
            self._status.update(values)
            self._status["last_checked"] = _now()

    def _set_error(self, message: str | None) -> None:
        with self._status_lock:
            self._status["last_error"] = message

    def status(self) -> dict[str, Any]:
        with self._status_lock:
            data = dict(self._status)
        data["browser_open"] = self.session.is_open()
        data["browser_busy"] = self.worker.busy
        data["headless"] = self.settings.browser.headless if not self.session.is_open() else self.session.headless
        return data

    # ------------------------------------------------------------------ actions

    def open_login(self) -> dict[str, Any]:
        def job(session: BrowserSession) -> dict[str, Any]:
            if self.settings.browser.headless:
                raise BrowserError(
                    "browser.headless is true, so login windows cannot be shown. Set headless = false in config.toml."
                )
            from urllib.parse import urlparse

            wa_match = urlparse(self.settings.whatsapp.url).netloc or "whatsapp.com"
            shipping_match = urlparse(self.settings.shipping.add_url).netloc or "mega-technology.info"
            session.launch(headless=False)
            wa_page = session.page_for(
                "whatsapp", self.settings.whatsapp.url, wa_match, activate=False
            )
            ship_page = session.page_for(
                "shipping", self.settings.shipping.add_url, shipping_match, activate=False
            )
            wa_page.wait_for_timeout(1200)
            wa_state: dict[str, Any] = {}
            try:
                wa_state = whatsapp.whatsapp_login_state(wa_page)
            except Exception:
                wa_state = {}
            try:
                ship_state = ship_page.evaluate(shipping.LOGIN_STATE_JS)
            except Exception:
                ship_state = {}
            try:
                wa_page.bring_to_front()
            except Exception:
                pass
            ship_url = str(ship_state.get("url", ""))
            shipping_logged_in: bool | None = None
            if "shippings.php" in ship_url and "action=add" in ship_url and not ship_state.get("password_visible"):
                shipping_logged_in = True
            elif ship_url:
                shipping_logged_in = False
            return {
                "whatsapp_logged_in": bool(wa_state.get("logged_in")) if wa_state else None,
                "shipping_logged_in": shipping_logged_in,
                "shipping_url": ship_url,
            }

        try:
            result = self._call(job, timeout=90)
        except BrowserError as exc:
            self._set_error(exc.message)
            raise
        self._set_status(
            whatsapp_logged_in=result.get("whatsapp_logged_in"),
            shipping_logged_in=result.get("shipping_logged_in"),
            last_error=None,
        )
        return result

    def check_sessions(self) -> dict[str, Any]:
        if not self.session.is_open() and not self.worker.busy:
            self._set_status(whatsapp_logged_in=None, shipping_logged_in=None, last_error=None)
            return self.status()

        def job(session: BrowserSession) -> dict[str, Any]:
            from urllib.parse import urlparse

            wa_match = urlparse(self.settings.whatsapp.url).netloc or "whatsapp.com"
            shipping_match = urlparse(self.settings.shipping.add_url).netloc or "mega-technology.info"
            wa_logged: bool | None = None
            ship_logged: bool | None = None
            wa_page = session.existing_page(wa_match)
            if wa_page is not None:
                try:
                    wa_logged = bool(whatsapp.whatsapp_login_state(wa_page).get("logged_in"))
                except Exception:
                    wa_logged = None
            try:
                ship_page = session.page_for(
                    "shipping", self.settings.shipping.add_url, shipping_match, activate=False
                )
                ship_page.goto(
                    self.settings.shipping.add_url, wait_until="domcontentloaded", timeout=60000
                )
                ship_page.wait_for_timeout(400)
                state = ship_page.evaluate(shipping.LOGIN_STATE_JS)
                url = str(state.get("url", ""))
                if state.get("password_visible"):
                    ship_logged = False
                elif "shippings.php" in url and "action=add" in url:
                    ship_logged = True
                else:
                    ship_logged = False
            except Exception:
                ship_logged = None
            return {"whatsapp_logged_in": wa_logged, "shipping_logged_in": ship_logged}

        try:
            result = self._call(job, timeout=90)
        except BrowserError as exc:
            self._set_error(exc.message)
            raise
        self._set_status(
            whatsapp_logged_in=result.get("whatsapp_logged_in"),
            shipping_logged_in=result.get("shipping_logged_in"),
            last_error=None,
        )
        return self.status()

    def fetch_recent(self) -> list[dict[str, Any]]:
        def job(session: BrowserSession) -> list[dict[str, Any]]:
            return whatsapp.fetch_recent_group_messages(session, self.settings)

        try:
            result = self._call(job, timeout=120)
        except SessionNotLoggedIn as exc:
            self._set_status(whatsapp_logged_in=False, last_error=exc.message)
            raise
        except BrowserError as exc:
            self._set_error(exc.message)
            raise
        self._set_status(whatsapp_logged_in=True, last_error=None)
        return result

    def inspect_shipping(self) -> dict[str, Any]:
        def job(session: BrowserSession) -> dict[str, Any]:
            return shipping.inspect_shipping_page(session, self.settings)

        try:
            result = self._call(job, timeout=120)
        except SessionNotLoggedIn as exc:
            self._set_status(shipping_logged_in=False, last_error=exc.message)
            raise
        except BrowserError as exc:
            self._set_error(exc.message)
            raise
        self._set_status(shipping_logged_in=True, last_error=None)
        return result

    def fill_shipping(
        self,
        draft_data: dict[str, Any],
        *,
        submit: bool,
        order_id: int | None = None,
        prefix: str = "order",
    ) -> dict[str, Any]:
        def job(session: BrowserSession) -> dict[str, Any]:
            return shipping.fill_shipping(
                session,
                self.settings,
                draft_data,
                submit=submit,
                order_id=order_id,
                prefix=prefix,
            )

        timeout = 150.0 if submit else 90.0
        try:
            result = self._call(job, timeout=timeout)
        except SessionNotLoggedIn as exc:
            self._set_status(shipping_logged_in=False, last_error=exc.message)
            raise
        except BrowserError as exc:
            self._set_error(exc.message)
            raise
        self._set_status(shipping_logged_in=True, last_error=None)
        return result

    def close(self) -> None:
        try:
            self.worker.stop()
            self.worker.join(timeout=15)
        except Exception:
            pass
        if self.worker.is_alive():
            try:
                self.session.close()
            except Exception:
                pass
