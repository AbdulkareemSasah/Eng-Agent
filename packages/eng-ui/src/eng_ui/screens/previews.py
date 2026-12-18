"""Previews of drawings and models, and the results browser.

A drawing (SVG, PNG, JPEG or PDF exported by a server) is served from ``/eng-preview/<id>`` and shown as an image or
in the window's PDF viewer, never as a page of its own: the response carries a sandbox policy, and an SVG inside an
``<img>`` cannot run a script. Images pan with a drag and zoom with the wheel or the buttons. A model is drawn as frame
lines in a 3D scene that orbits, pans and zooms; the members the run changed are drawn in the accent color.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, MutableMapping, Sequence
from dataclasses import dataclass
from typing import Any

from nicegui import app as nicegui_app
from nicegui import ui

from eng_ui import theme
from eng_ui.context import UiContext
from eng_ui.gateway import GatewayError, HarnessGateway, Preview, PreviewKind, PreviewSummary, RunDetail, Segment
from eng_ui.screens._common import badge, button, card, clickable, empty, go, mono, page_header, run_title, stamp
from eng_ui.screens.run_engineering import NEAR_LIMIT, ratio_state

PREVIEW_URL = "/eng-preview"
IMAGE_MEDIA = ("image/svg+xml", "image/png", "image/jpeg")
PDF_MEDIA = "application/pdf"

# Pan and zoom for every ``.eng-viewer`` on the page, by event delegation, so a viewer needs no setup of its own.
SCRIPT = """<script>
(function () {
  const views = new WeakMap();
  function view(el) { let v = views.get(el); if (!v) { v = { x: 0, y: 0, k: 1 }; views.set(el, v); } return v; }
  function draw(el) {
    const v = view(el), stage = el.querySelector(".eng-viewer-stage");
    if (stage) stage.style.transform = "translate(" + v.x + "px, " + v.y + "px) scale(" + v.k + ")";
  }
  function clamp(k) { return Math.min(20, Math.max(0.1, k)); }
  window.engZoom = function (id, factor) {
    const el = document.getElementById(id); if (!el) return;
    const v = view(el);
    if (factor === 0) { v.x = 0; v.y = 0; v.k = 1; } else { v.k = clamp(v.k * factor); }
    draw(el);
  };
  document.addEventListener("wheel", function (e) {
    const el = e.target.closest && e.target.closest(".eng-viewer"); if (!el) return;
    e.preventDefault();
    const v = view(el); v.k = clamp(v.k * (e.deltaY < 0 ? 1.15 : 1 / 1.15)); draw(el);
  }, { passive: false });
  let drag = null;
  document.addEventListener("pointerdown", function (e) {
    const el = e.target.closest && e.target.closest(".eng-viewer"); if (!el) return;
    const v = view(el); drag = { el: el, sx: e.clientX - v.x, sy: e.clientY - v.y }; el.classList.add("is-dragging");
  });
  document.addEventListener("pointermove", function (e) {
    if (!drag) return; const v = view(drag.el); v.x = e.clientX - drag.sx; v.y = e.clientY - drag.sy; draw(drag.el);
  });
  document.addEventListener("pointerup", function () {
    if (drag) { drag.el.classList.remove("is-dragging"); drag = null; }
  });
})();
</script>"""


Message = MutableMapping[str, Any]
SAFE_HEADERS = (
    ("content-security-policy", "sandbox"),
    ("x-content-type-options", "nosniff"),
    ("cache-control", "no-store"),
)


@dataclass(frozen=True)
class Served:
    status: int
    media: str = "text/plain; charset=utf-8"
    body: bytes = b""


def preview_response(gateway: HarnessGateway, preview_id: str) -> Served:
    """The bytes of a drawing, or 404: a model is drawn by the page, and only the known media types are served."""
    found = gateway.preview(preview_id)
    if found is None or not found.data or found.summary.media not in (*IMAGE_MEDIA, PDF_MEDIA):
        return Served(404, body=b"not found")
    return Served(200, found.summary.media, found.data)


# Where the byte route gets its gateway at request time: a fixed gateway, the context itself (whose gateway the
# /start screen can switch from demo to harness mid-session), or a callable returning the current one.
GatewaySource = HarnessGateway | UiContext | Callable[[], HarnessGateway]


def _resolve_gateway(source: GatewaySource) -> HarnessGateway:
    """The gateway `source` names right now (a context's gateway can change while the app runs)."""
    if isinstance(source, UiContext):
        return source.gateway
    if callable(source):
        return source()
    return source


class PreviewFiles:
    """A plain ASGI app under ``/eng-preview``: GET or HEAD ``/<preview id>``. The launch-token middleware in front of
    it still applies, so only this window's session reads a drawing. The gateway is resolved on every request, so
    a context switched on the first screen (demo to harness) serves its previews from the new gateway."""

    def __init__(self, gateway: GatewaySource) -> None:
        self._source = gateway

    @property
    def gateway(self) -> HarnessGateway:
        """The gateway serving now (resolved per request, never the one captured when this was mounted)."""
        return _resolve_gateway(self._source)

    async def __call__(
        self, scope: Message, receive: Callable[[], Awaitable[Message]], send: Callable[[Message], Awaitable[None]]
    ) -> None:
        if scope.get("type") != "http":
            return
        method = str(scope.get("method", "GET"))
        preview_id = str(scope.get("path", "")).rstrip("/").rsplit("/", 1)[-1]
        served = Served(405, body=b"method not allowed")
        if method in ("GET", "HEAD"):
            served = preview_response(self.gateway, preview_id)
        headers = [(b"content-type", served.media.encode()), (b"content-length", str(len(served.body)).encode())]
        headers += [(name.encode(), value.encode()) for name, value in SAFE_HEADERS]
        await send({"type": "http.response.start", "status": served.status, "headers": headers})
        await send({"type": "http.response.body", "body": b"" if method == "HEAD" else served.body})


def serve_previews(gateway: GatewaySource) -> None:
    """Mount the drawing route once per process, resolving its gateway per request (see `PreviewFiles`); a later
    call with a newer source (a fresh page root) repoints the mounted route at it."""
    for route in nicegui_app.routes:
        if getattr(route, "path", "") == PREVIEW_URL:
            mounted = getattr(route, "app", None)
            if isinstance(mounted, PreviewFiles):
                mounted._source = gateway
            return
    nicegui_app.mount(PREVIEW_URL, PreviewFiles(gateway))


def _model(ctx: UiContext, found: Preview) -> None:
    """The analysis model as frame lines, colored by what the run changed, or by each member's design ratio (D/C).
    The ratio colors are the display band of the run screen (``NEAR_LIMIT``), not a design limit."""
    points = [p for s in found.frames for p in (s.start, s.end)]
    xs, ys, zs = ([p[i] for p in points] for i in range(3))
    center = ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, (min(zs) + max(zs)) / 2)
    span = max(max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs), 1.0)
    tokens = theme.load_tokens()
    member = {"column": tokens.accents["blue"], "beam": tokens.colors["dark"]["text-muted"]}
    plain = tokens.colors["dark"]["text-subtle"]
    changed_color = tokens.accents["coral"]
    band = {"ok": tokens.accents["success"], "warn": tokens.accents["warning"], "error": tokens.accents["danger"]}
    has_ratio = any(s.ratio is not None for s in found.frames)
    shown = {"by": "changes"}

    def color_of(seg: Segment) -> str:
        if shown["by"] == "ratio":
            return band.get(ratio_state(seg.ratio), plain) if seg.ratio is not None else plain
        return changed_color if seg.changed else member.get(seg.role, plain)

    if has_ratio:
        ui.toggle(
            {"changes": ctx.tr("preview.by_changes"), "ratio": ctx.tr("preview.by_ratio")},
            value="changes",
            on_change=lambda e: pick(str(e.value)),
        ).props("dense no-caps unelevated").classes("eng-seg").mark("preview-color")

    @ui.refreshable
    def draw() -> None:
        with ui.scene(height=520, grid=False).classes("w-full eng-scene").mark("preview-model") as scene:
            for seg in found.frames:
                start = [seg.start[i] - center[i] for i in range(3)]
                end = [seg.end[i] - center[i] for i in range(3)]
                scene.line(start, end).material(color_of(seg))
        scene.move_camera(x=span * 1.2, y=-span * 1.4, z=span * 0.9, look_at_x=0, look_at_y=0, look_at_z=0)
        if shown["by"] == "ratio":
            with ui.row().classes("items-center gap-4").mark("preview-ratio-legend"):
                for state, text in (
                    ("ok", ctx.tr("preview.ratio_ok", near=f"{NEAR_LIMIT:.2f}")),
                    ("warn", ctx.tr("preview.ratio_near", near=f"{NEAR_LIMIT:.2f}")),
                    ("error", ctx.tr("preview.ratio_over")),
                ):
                    with ui.row().classes("items-center gap-2"):
                        ui.element("span").classes("eng-legend").style(f"background:{band[state]}")
                        ui.label(text).classes("eng-small eng-muted")
                worst = max((s for s in found.frames if s.ratio is not None), key=lambda s: s.ratio or 0.0)
                ui.label(ctx.tr("preview.ratio_worst", member=worst.label, ratio=f"{worst.ratio:.2f}")).classes(
                    "eng-small"
                ).mark("preview-worst")
            return
        changed = sorted({s.label for s in found.frames if s.changed and s.label})
        text = ctx.tr("preview.changed", members=", ".join(changed)) if changed else ctx.tr("preview.unchanged")
        with ui.row().classes("items-center gap-3"):
            ui.element("span").classes("eng-legend").style(f"background:{changed_color}")
            ui.label(text).classes("eng-small eng-muted").mark("preview-changed")

    def pick(value: str) -> None:
        shown["by"] = value
        draw.refresh()

    draw()


def _image(ctx: UiContext, found: Preview) -> None:
    src = f"{PREVIEW_URL}/{found.summary.preview_id}"
    with (
        ui.element("div").classes("eng-viewer w-full").mark("preview-image") as viewer,
        ui.element("div").classes("eng-viewer-stage"),
    ):
        ui.element("img").props(f'src="{src}" alt="{found.summary.file_name}" draggable="false"')
    target = f"c{viewer.id}"
    with ui.row().classes("gap-2"):
        for icon, factor, mark in (("zoom_in", "1.25", "in"), ("zoom_out", "0.8", "out"), ("fit_screen", "0", "fit")):
            zoom_button = (
                ui.button(icon=icon, on_click=_zoomer(target, factor)).props("flat round dense").mark(f"zoom-{mark}")
            )
            zoom_button.props["aria-label"] = ctx.tr(f"preview.zoom_{mark}")
        ui.label(ctx.tr("preview.pan_hint")).classes("eng-small eng-subtle self-center")


def _zoomer(target: str, factor: str) -> Callable[[], None]:
    def zoom() -> None:
        ui.run_javascript(f"engZoom('{target}', {factor})")

    return zoom


def viewer(ctx: UiContext, found: Preview) -> None:
    s = found.summary
    if s.kind is PreviewKind.MODEL:
        _model(ctx, found)
    elif s.media == PDF_MEDIA:
        ui.element("iframe").props(f'src="{PREVIEW_URL}/{s.preview_id}" title="{s.title}"').classes("eng-pdf").mark(
            "preview-pdf"
        )
    elif s.media in IMAGE_MEDIA:
        _image(ctx, found)
    else:
        empty(ctx.tr("preview.unsupported", media=s.media), "broken_image")


def preview_page(ctx: UiContext, preview_id: str) -> None:
    found = ctx.gateway.preview(preview_id)
    if found is None:
        page_header(ctx.tr("preview.title"), back=(ctx.tr("back"), "/results"))
        empty(ctx.tr("preview.not_found"), "search_off")
        return
    s = found.summary
    subtitle = f"{s.source} · {s.file_name}" + (f" · {stamp(s.at)}" if s.at else "")
    with page_header(s.title, subtitle, back=(ctx.tr("back"), f"/runs/{s.run_id}")), ui.row().classes("gap-2"):
        badge(ctx.tr(f"preview.kind.{s.kind.value}"), "info")
        if found.data:
            button(
                ctx.tr("preview.download"),
                kind="secondary",
                icon="download",
                small=True,
                on_click=lambda: ui.download.content(found.data, s.file_name or s.preview_id, media_type=s.media),
            ).mark("preview-download")
    viewer(ctx, found)
    if s.kind is PreviewKind.MODEL:
        ui.label(ctx.tr("preview.model_hint")).classes("eng-small eng-subtle q-mt-sm")


def preview_cards(ctx: UiContext, previews: Sequence[PreviewSummary]) -> None:
    """Small cards that open each preview; used in the run view and the results browser."""
    with ui.grid(columns="repeat(auto-fill, minmax(240px, 1fr))").classes("w-full gap-3"):
        for p in previews:
            with clickable(
                card().classes("gap-1 cursor-pointer eng-preview-card").mark(f"preview-{p.preview_id}"),
                go(f"/previews/{p.preview_id}"),
            ):
                with ui.row().classes("items-center gap-2 no-wrap"):
                    ui.icon("view_in_ar" if p.kind is PreviewKind.MODEL else "draw").classes("eng-muted text-xl")
                    ui.label(p.title).classes("eng-body text-weight-bold ellipsis")
                mono(f"{p.source} · {p.file_name}", muted=True).classes("ellipsis")


def results(ctx: UiContext) -> None:
    """The runs' outputs as an engineer reads them: grouped by run, newest first, each run with its title, state and
    whether it is signed, then what the harness gave it (report, calculation note, schedules, exported drawings).
    Nothing is computed: a run that gave nothing yet is not listed."""
    gw = ctx.gateway
    page_header(ctx.tr("results.title"), ctx.tr("results.subtitle"))
    search = (
        ui.input(placeholder=ctx.tr("results.search"))
        .props("outlined dense clearable")
        .classes("w-full max-w-md q-mb-md")
        .mark("results-search")
    )
    summaries = sorted(gw.runs(), key=lambda r: r.started_at, reverse=True)
    groups = [g for g in (run_outputs(ctx, s.run_id) for s in summaries) if g is not None]

    @ui.refreshable
    def body() -> None:
        query = str(search.value or "").strip().lower()
        shown = [g for g in groups if not query or query in g.words]
        if not groups:
            empty(ctx.tr("results.empty_how"), "inventory_2")
            return
        if not shown:
            empty(ctx.tr("results.none_match"), "search_off")
            return
        for group in shown:
            result_group(ctx, group)

    search.on_value_change(lambda _e: body.refresh())
    body()


@dataclass(frozen=True)
class RunOutputs:
    detail: RunDetail
    report: str  # the report as the harness wrote it, "" when it wrote none
    calc_note: bool
    schedule: int
    quantities: int
    previews: tuple[PreviewSummary, ...]
    words: str  # what the search looks in: the run's title and its outputs' titles


def run_outputs(ctx: UiContext, run_id: str) -> RunOutputs | None:
    """What the harness gave one run, each read on its own (a part it does not serve counts as nothing)."""
    gw = ctx.gateway
    detail = gw.run(run_id)
    if detail is None:
        return None
    try:
        report = gw.report_html(run_id, ctx.lang)
    except GatewayError:
        report = ""
    try:
        e = gw.run_engineering(run_id)
        calc_note, schedule, quantities = bool(e.traces or e.verdicts), len(e.schedule), len(e.quantities)
    except GatewayError:
        calc_note, schedule, quantities = False, 0, 0
    try:
        previews = tuple(gw.previews(run_id))
    except GatewayError:
        previews = ()
    if not (report or calc_note or schedule or quantities or previews):
        return None
    s = detail.summary
    words = " ".join((s.title, s.title_en, s.title_ar, s.workflow_id, *(p.title for p in previews))).lower()
    return RunOutputs(detail, report, calc_note, schedule, quantities, previews, words)


def result_group(ctx: UiContext, group: RunOutputs) -> None:
    s = group.detail.summary
    with card().classes("w-full gap-3 q-mb-md").mark(f"results-run-{s.run_id}"):
        with ui.row().classes("w-full items-center no-wrap gap-2"):
            ui.link(run_title(ctx, s), f"/runs/{s.run_id}").classes("eng-h2 col").mark(f"results-open-{s.run_id}")
            badge(ctx.tr(f"state.{s.state.value}"), s.state.value)
            if group.detail.draft:
                badge(ctx.tr("run.draft"), "waiting")
            else:
                badge(ctx.tr("run.signed"), "ok")
        ui.label(stamp(s.started_at)).classes("eng-small eng-muted")
        with ui.row().classes("items-center gap-2"):
            if group.report:

                def download(content: str = group.report, run_id: str = s.run_id) -> None:
                    ui.download.content(content, f"{run_id}-report.html", media_type="text/html")

                button(ctx.tr("results.download_report"), icon="description", small=True, on_click=download).mark(
                    f"results-report-{s.run_id}"
                )
            if group.calc_note:
                button(
                    ctx.tr("eng.calc.note"), icon="calculate", small=True, on_click=go(f"/runs/{s.run_id}/calc-note")
                ).mark(f"results-calc-{s.run_id}")
            if group.schedule:
                button(
                    ctx.tr("results.schedule", n=group.schedule), icon="table_view", small=True,
                    on_click=go(f"/runs/{s.run_id}"),
                ).mark(f"results-schedule-{s.run_id}")  # fmt: skip
            if group.quantities:
                button(
                    ctx.tr("results.quantities", n=group.quantities), icon="inventory", small=True,
                    on_click=go(f"/runs/{s.run_id}"),
                ).mark(f"results-quantities-{s.run_id}")  # fmt: skip
        if group.previews:
            preview_cards(ctx, group.previews)
