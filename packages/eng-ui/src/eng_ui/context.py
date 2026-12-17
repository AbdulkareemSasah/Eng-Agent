"""What every screen receives: the gateway, the language and whether the data is demo data."""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field

from eng_ui.conversations import ConversationStore
from eng_ui.gateway import GatewayError, HarnessGateway
from eng_ui.i18n import Lang, t
from eng_ui.project_folders import conversations_path


@dataclass
class UiContext:
    gateway: HarnessGateway
    lang: Lang = "ar"
    demo: bool = True
    engineer: str = ""  # remembered for the session after the first answer
    dark: bool = True
    # The native window's file dialog (None in the browser, where the path is typed); returns the chosen path.
    pick_file: Callable[[], Awaitable[str | None]] | None = None
    # The native window's folder dialog, for the first screen (None in the browser, where the path is typed).
    pick_folder: Callable[[], Awaitable[str | None]] | None = None
    # The environ the launch was planned with (ENG_WORKSPACE, ENG_UI_HOME); the process's own when None. Screens
    # that record a folder (the first screen) pass this mapping on, never the owner's real app data by accident.
    environ: Mapping[str, str] | None = None
    # True until the engineer chooses a workspace folder or the demo data on the first screen (route /start).
    start_pending: bool = False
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
    side_refresh: Callable[[], object] | None = None  # the side bar redraws when a thread changes what it lists
    conversations: ConversationStore = field(default_factory=ConversationStore)  # in memory unless main() sets a file
    # main() sets this: the conversations then live in the open project's <folder>/.eng/conversations.json
    conversations_in_project: bool = False
    conversations_folder: str = ""

    def sync_conversations(self) -> ConversationStore:
        """The open project's conversations: the store follows the project when they live in its .eng folder."""
        if not self.conversations_in_project:
            return self.conversations
        try:
            project = self.gateway.active_project()
        except GatewayError:
            return self.conversations
        folder = project.folder if project is not None else ""
        if folder and folder != self.conversations_folder:
            self.conversations = ConversationStore(conversations_path(folder))
            self.conversations_folder = folder
        return self.conversations

    @property
    def effective_environ(self) -> Mapping[str, str]:
        """The launch environ: the mapping this context was built with, else the process's."""
        return self.environ if self.environ is not None else os.environ

    @property
    def engineer_name(self) -> str:
        """The name that answers: the last one typed in this session, else the profile's."""
        return self.engineer or self.gateway.profile().name

    @property
    def answering_name(self) -> str:
        """The name an answer is signed with: the session's, else the profile's (see ``engineer_name``)."""
        return self.engineer_name

    def tr(self, key: str, **values: object) -> str:
        return t(key, self.lang, **values)
