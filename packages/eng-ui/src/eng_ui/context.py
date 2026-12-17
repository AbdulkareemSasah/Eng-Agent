"""What every screen receives: the gateway, the language and whether the data is demo data."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from eng_ui.gateway import HarnessGateway
from eng_ui.i18n import Lang, t


@dataclass
class UiContext:
    gateway: HarnessGateway
    lang: Lang = "ar"
    demo: bool = True
    engineer: str = ""  # remembered for the session after the first answer
    dark: bool = True
    # The native window's file dialog (None in the browser, where the path is typed); returns the chosen path.
    pick_file: Callable[[], Awaitable[str | None]] | None = None
    next_workflow: str = ""  # the workflow the catalog asked the run setup to open with
    next_model: str = ""  # the model file Home asked the run setup to open with, read and cleared there
    current_path: str = ""  # the page this window is on, set by the app shell as it routes
    next_server: tuple[str, str] = (
        "",
        "",
    )  # (server name, program) the programs page asked the server form to start with
    # Settings sections and run tabs already asked whether the gateway serves them (path or tab -> served);
    # linking does not change while the app runs.
    served: dict[str, bool] = field(default_factory=dict)
    open_on_work: bool = False  # the app's first window opens on the waiting or latest run instead of Home

    @property
    def engineer_name(self) -> str:
        """The name that answers: the last one typed in this session, else the profile's."""
        return self.engineer or self.gateway.profile().name

    def tr(self, key: str, **values: object) -> str:
        return t(key, self.lang, **values)
