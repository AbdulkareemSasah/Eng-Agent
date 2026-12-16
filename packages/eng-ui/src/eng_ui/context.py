"""What every screen receives: the gateway, the language and whether the data is demo data."""

from __future__ import annotations

from dataclasses import dataclass

from eng_ui.gateway import HarnessGateway
from eng_ui.i18n import Lang, t


@dataclass
class UiContext:
    gateway: HarnessGateway
    lang: Lang = "ar"
    demo: bool = True
    engineer: str = ""  # remembered for the session after the first answer
    dark: bool = True

    def tr(self, key: str, **values: object) -> str:
        return t(key, self.lang, **values)
