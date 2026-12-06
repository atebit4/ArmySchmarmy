# Army workspace, unit selection, and points controls.

from nicegui import ui

from backend.army import CATALOG, POINTS_FORMATS, UNIT_CATEGORIES, unit_category
from frontend.styles import set_button_red, set_toggle_selected_grey


class ArmyPanel:
    # Own army controls while the Army model handles list validation.

    def __init__(self, army):
        # Build the workspace around this tab's army and create its dialog.
        self.army = army
        self.is_unlocked = False
        self.dialog_category = None  # section the add-unit dialog was opened from; None means any unit
        with ui.column().classes("flex-1 min-w-0 app-panel locked") as self.panel:
            with ui.row().classes("w-full panel-heading"):
                ui.label("Army Workshop").classes("translate-x-1")
                self.points_toggle = ui.toggle(
                    {points: f"{points} ({name})" for points, name in POINTS_FORMATS.items()},
                    value=self.army.points_limit,
                    on_change=self.change_points_limit,
                ).classes("battle-size-toggle")
                set_toggle_selected_grey(self.points_toggle)
            self.army_area = ui.column().classes("panel-content border p-2")
            with ui.column().classes("w-full panel-footer"):
                self.add_unit_button = ui.button("Add unit", on_click=lambda: self.open_add_unit_dialog()).classes("w-full")
                set_button_red(self.add_unit_button)
                self.add_unit_button.disable()
                self.totals_label = ui.label().classes("-translate-y-2").style("white-space: pre")
            with self.army_area:
                self.army_list()
        self.create_add_unit_dialog()

    def create_add_unit_dialog(self):
        # Create the unit picker once so its controls can retain their state.
        with ui.dialog() as self.add_unit_dialog, ui.card().classes("min-w-[320px]"):
            self.dialog_title = ui.label("Add unit").classes("text-lg")
            self.faction_select = ui.select(
                sorted({unit.faction for unit in CATALOG.values()}),
                label="Faction", on_change=self.change_faction,
            ).classes("w-full")
            self.unit_select = ui.select({}, label="Unit", with_input=True).classes("w-full")
            self.unit_select.disable()
            self.count_input = ui.number("Copies", value=1, min=1, max=6, precision=0).classes("w-full")
            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=self.add_unit_dialog.close).props("flat")
                ui.button("Add", on_click=self.add_unit)

    def unlock(self):
        # Enable army editing after the page has been started.
        self.panel.classes(remove="locked")
        self.is_unlocked = True
        self.add_unit_button.enable()
        self.army_list.refresh()  # enable the section + buttons

    @ui.refreshable
    def army_list(self):
        # Render every section, even empty ones, with its total and a + button that adds a unit of that kind.
        sections = {category: [] for category in UNIT_CATEGORIES}
        for unit_id, count in self.army.units.items():
            sections[unit_category(CATALOG[unit_id])].append((CATALOG[unit_id], count))
        for category, entries in sections.items():
            with ui.row().classes("w-full items-center no-wrap unit-category"):
                ui.label(category).classes("flex-1")
                ui.label(f"{sum(unit.points * count for unit, count in entries)} pts")
                add_button = ui.button(icon="add", on_click=lambda category=category: self.open_add_unit_dialog(category))
                add_button.props("flat dense round size=sm").tooltip(f"Add to {category}")
                add_button.set_enabled(self.is_unlocked)
            for unit, count in entries:
                with ui.row().classes("w-full items-center no-wrap"):
                    ui.label(f"{count} x {unit.name}").classes("flex-1")
                    ui.label(f"{unit.points * count} pts")
                    ui.button(icon="remove", on_click=lambda unit_id=unit.id: self.remove_unit(unit_id)).props("flat dense round size=sm")
        self.totals_label.text = f"{self.army.format_name}  Points: {self.army.total_points}/{self.army.points_limit}"

    def unit_options(self, faction):
        # List units for the selected faction, and section if the dialog came from a + button.
        return {
            unit.id: f"{unit.name} ({unit.points} pts)"
            for unit in sorted(CATALOG.values(), key=lambda unit: unit.name)
            if unit.faction == faction and self.dialog_category in (None, unit_category(unit))
        }

    def change_faction(self, event):
        # Update the unit picker when the selected faction changes.
        self.unit_select.set_options(self.unit_options(event.value), value=None)
        self.unit_select.set_enabled(event.value is not None)

    def open_add_unit_dialog(self, category=None):
        # Prepare the picker using the army's faction to prevent mixed lists, limited to one section if given.
        self.dialog_category = category
        self.dialog_title.text = f"Add {category}" if category else "Add unit"
        faction = self.army.faction or self.faction_select.value
        self.faction_select.set_value(faction)
        self.faction_select.set_enabled(self.army.faction is None)
        # set_value doesn't fire on_change when the faction is unchanged, so refresh the units for this section
        self.unit_select.set_options(self.unit_options(faction) if faction else {}, value=None)
        self.unit_select.set_enabled(faction is not None)
        self.add_unit_dialog.open()

    def add_unit(self):
        # Add the chosen unit through the model and show any validation error.
        if not self.unit_select.value:
            ui.notify("Pick a faction and a unit first.", position="bottom", timeout=5000)
            return
        try:
            self.army.add_unit(self.unit_select.value, int(self.count_input.value or 1))
        except ValueError as error:
            ui.notify(str(error), position="bottom", timeout=5000)
            return
        self.add_unit_dialog.close()
        self.army_list.refresh()

    def change_points_limit(self, event):
        # Apply a selected battle size and restore the control if it is invalid.
        try:
            self.army.set_points_limit(event.value)
        except ValueError as error:
            ui.notify(str(error), position="bottom", timeout=5000)
            self.points_toggle.set_value(self.army.points_limit)
            return
        self.army_list.refresh()

    def load_units(self, units, points_limit):
        # Replace the army with a list built elsewhere (the Servitor); units must already be validated.
        self.army.units.clear()
        self.army.points_limit = points_limit
        for unit_id, count in units.items():
            self.army.add_unit(unit_id, count)
        self.points_toggle.set_value(points_limit)
        self.army_list.refresh()

    def remove_unit(self, unit_id):
        # Remove one unit through the model and refresh the displayed army.
        self.army.remove_unit(unit_id)
        self.army_list.refresh()
