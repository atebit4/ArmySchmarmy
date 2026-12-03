# Compose the application's page from independent interface panels.

from nicegui import ui

from backend.army import Army
from frontend.army_panel import ArmyPanel
from frontend.chat_panel import ChatPanel
from frontend.decorations import add_decorations
from frontend.styles import PAGE_CSS, set_button_red


@ui.page("/")
def index():
    # Build an isolated page so each browser tab has its own army.
    ui.add_css(PAGE_CSS)
    army = Army()

    def start_app():
        # Unlock both panels together when the user starts the app.
        overlay.visible = False
        wires.classes(remove="wire-locked")
        chat.unlock()
        workspace.unlock()
        build_button.visible = False
        ui.notify("Ready to build your army.", position="bottom", timeout=5000)

    with ui.element("div").classes("relative w-full flex flex-col md:flex-row app-layout"):
        wires = add_decorations()
        # the workspace is created after the chat, so look it up when the Servitor finishes
        chat = ChatPanel(army, on_list_built=lambda units, points: workspace.load_units(units, points))
        build_button = ui.button("Build\nArmy", on_click=start_app).classes(
            "build-button self-center"
        ).props("unelevated")
        set_button_red(build_button)
        workspace = ArmyPanel(army)
        overlay = ui.element("div").classes("app-overlay")
