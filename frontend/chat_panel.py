# Chat controls and their behavior.

import re
import threading

from nicegui import run, ui

from backend import servitor
from frontend.styles import set_button_red

# messages like "fix my list" or "improve this army" work on the list already in the Army Workshop
IMPROVE_REQUEST = re.compile(r"\b(improve|fix|repair|optimi[sz]e|tweak|change)\b.*\b(list|army)\b", re.IGNORECASE)
# messages like "rate my army" or "how good is this list" get a judgment of the Workshop's army with suggested changes
REVIEW_REQUEST = re.compile(r"\b(review|rate|rating|judge|evaluate|assess|critique|grade)\b|\bhow (good|strong|bad)\b"
                            r"|\bwhat do you think\b|\bthoughts on\b|\bopinion\b", re.IGNORECASE)


class ChatPanel:
    # Own the chat widgets so messaging stays separate from army editing.

    def __init__(self, army, on_list_built):
        # Build a locked chat panel so it is ready when the page starts.
        self.army = army
        self.on_list_built = on_list_built
        self.is_unlocked = False
        self.model_settings = servitor.ModelSettings()
        self.cancel_event = None  # set by the Stop button; a new one per request
        self.busy = False
        with ui.column().classes("flex-1 min-w-0 app-panel locked") as self.panel:
            with ui.row().classes("w-full panel-heading"):
                ui.label("Army Assistant").style(
                    "font-size: 1.2rem; font-weight: bold;"
                ).classes("translate-x-1")
                ui.button("AI settings", on_click=self.open_settings).props("flat dense")
            with ui.scroll_area().classes("panel-content border chat-area") as self.scroll_area:
                with ui.column().classes("w-full p-2"):
                    self.placeholder = ui.label("Chat messages will appear here.").classes("chat-placeholder")
                    self.history = ui.column().classes("w-full")
            self.scroll_area.on("click", self.focus_input)
            with ui.row().classes("w-full no-wrap panel-footer"):
                self.message_input = ui.input(placeholder="Describe your army...").classes("flex-1 message-input")
                self.message_input.disable()
                self.message_input.on("keydown.enter", self.send_message)
                self.send_button = ui.button("Send", on_click=self.send_or_stop)
                set_button_red(self.send_button)
                self.send_button.disable()
        self.create_settings_dialog()

    def create_settings_dialog(self):
        # Let each page session choose which Ollama model the Servitor uses.
        with ui.dialog() as self.settings_dialog, ui.card().classes("min-w-[320px]"):
            ui.label("AI settings").classes("text-lg")
            self.model_input = ui.select(list(servitor.MODEL_CHOICES), label="Ollama model",
                                         value=self.model_settings.model).classes("w-full")
            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=self.settings_dialog.close).props("flat")
                ui.button("Save", on_click=self.save_settings)

    def open_settings(self):
        # Show the saved model, so a choice left unsaved with Cancel isn't shown as the current one.
        self.model_input.set_value(self.model_settings.model)
        self.settings_dialog.open()

    def save_settings(self):
        # Snapshot the chosen model for subsequent requests.
        if not self.model_input.value:
            ui.notify("Choose a model.", position="bottom", timeout=5000)
            return
        self.model_settings = servitor.ModelSettings(model=self.model_input.value)
        self.settings_dialog.close()
        ui.notify("AI settings saved for this session.", position="bottom", timeout=5000)

    def unlock(self):
        # Enable chat controls when the page's start button is pressed.
        self.panel.classes(remove="locked")
        self.is_unlocked = True
        self.message_input.enable()
        self.send_button.enable()

    def focus_input(self):
        # Focus the message box after a click in the unlocked chat history.
        if self.is_unlocked:
            self.message_input.run_method("focus")

    def add_message(self, text, *, sent, markdown=False):
        # Keep outgoing and incoming messages on their respective sides.
        self.placeholder.visible = False
        with self.history:
            alignment = "justify-end" if sent else "justify-start"
            with ui.row().classes(f"w-full {alignment}"):
                name = "You" if sent else "Machine Spirit"
                if markdown:
                    with ui.chat_message(name=name, sent=sent).classes("chat-bubble") as message:
                        ui.markdown(text)
                else:
                    message = ui.chat_message(text, name=name, sent=sent).classes("chat-bubble")
        self.scroll_area.scroll_to(percent=1.0)
        # long markdown replies finish laying out after the first scroll, so scroll again once they have
        ui.timer(0.3, lambda: self.scroll_area.scroll_to(percent=1.0), once=True)
        return message

    def set_busy(self, busy):
        # Block new requests while the Servitor works and turn Send into Stop; the LLM handles one request at a time.
        self.busy = busy
        self.message_input.set_enabled(not busy)
        self.send_button.set_text("Stop" if busy else "Send")
        self.send_button.enable()

    async def send_or_stop(self):
        # The footer button sends a message, or stops the Servitor while it is working.
        if self.busy:
            self.stop_generation()
        else:
            await self.send_message()

    def stop_generation(self):
        # Ask the Servitor thread to stop; it checks the event between tokens and before each draft.
        if self.cancel_event:
            self.cancel_event.set()
            self.send_button.disable()  # ignore repeat clicks until the thread has stopped

    async def send_message(self):
        # Send the request to the Servitor without freezing the page, then show its list.
        message = self.message_input.value.strip()
        if not message or self.busy:
            return
        self.add_message(message, sent=True)
        self.message_input.value = ""
        if REVIEW_REQUEST.search(message):
            await self.review_army(message)
            return
        self.set_busy(True)
        self.cancel_event = threading.Event()
        improving = bool(self.army.units) and IMPROVE_REQUEST.search(message)
        thinking = self.add_message("Consulting the datasheets...", sent=False)
        try:
            if improving:
                result = await run.io_bound(servitor.improve_list, dict(self.army.units), self.army.points_limit,
                                            message, settings=self.model_settings, cancel=self.cancel_event)
            else:
                # a request that names no points uses the battle size selected in the Army Workshop
                result = await run.io_bound(servitor.build_list, message, settings=self.model_settings,
                                            cancel=self.cancel_event, default_points=self.army.points_limit)
        except servitor.ServitorCancelled:
            # nothing is loaded into the Workshop for a stopped request
            thinking.delete()
            self.add_message("Stopped.", sent=False)
            return
        except servitor.ServitorError as error:
            thinking.delete()
            self.add_message(f"The Machine Spirit is silent: {error}", sent=False)
            ui.notify("The AI assistant is offline; you can still build by hand.", position="bottom", timeout=5000)
            return
        finally:
            self.set_busy(False)
        thinking.delete()
        self.add_message(self.format_result(result), sent=False, markdown=True)
        if result.is_legal:
            self.on_list_built(result.units, result.preferences["points_limit"])
            ui.notify("The list has been loaded into the Army Workshop.", position="bottom", timeout=5000)
        self.message_input.run_method("focus")

    async def review_army(self, message):
        # Judge the Workshop's army and offer the suggested changes behind an Apply button.
        if not self.army.units:
            self.add_message("There is no army in the Workshop to review yet. Add some units, or describe the army "
                             "you want and I will build one.", sent=False)
            return
        reviewed_units = dict(self.army.units)
        self.set_busy(True)
        self.cancel_event = threading.Event()
        thinking = self.add_message("Inspecting your army...", sent=False)
        try:
            review = await run.io_bound(servitor.review_list, reviewed_units, self.army.points_limit, message,
                                        settings=self.model_settings, cancel=self.cancel_event)
        except servitor.ServitorCancelled:
            thinking.delete()
            self.add_message("Stopped.", sent=False)
            return
        except servitor.ServitorError as error:
            thinking.delete()
            self.add_message(f"The Machine Spirit is silent: {error}", sent=False)
            return
        finally:
            self.set_busy(False)
        thinking.delete()
        bubble = self.add_message(self.format_review(review), sent=False, markdown=True)
        if review.has_changes:
            with bubble:
                apply_button = ui.button("Apply changes").props("unelevated dense").classes("mt-2")
                set_button_red(apply_button)
            apply_button.on_click(lambda: self.apply_review(review, reviewed_units, apply_button))
        self.message_input.run_method("focus")

    def apply_review(self, review, reviewed_units, button):
        # Load the reviewed army with its changes, unless the player has edited the army since the review.
        if self.army.units != reviewed_units or self.army.points_limit != review.points_limit:
            ui.notify("The army has changed since this review; ask for a new review.", position="bottom", timeout=5000)
            return
        self.on_list_built(review.proposed_units, review.points_limit)
        button.disable()
        button.set_text("Applied")
        ui.notify("The changes have been applied in the Army Workshop.", position="bottom", timeout=5000)

    @staticmethod
    def format_review(review):
        # Show the judgment, then the suggested changes with point deltas checked by the rules validator.
        lines = [f"**Rating: {review.rating}/10**", "", review.verdict]
        if review.current_errors:
            lines += ["", "**Rules problems in the current army:**", ""] + [f"- {e}" for e in review.current_errors]
        if review.strengths:
            lines += ["", "**Strengths**", ""] + [f"- {item}" for item in review.strengths]
        if review.weaknesses:
            lines += ["", "**Weaknesses**", ""] + [f"- {item}" for item in review.weaknesses]
        if review.has_changes:
            lines += ["", "**Suggested changes**", ""]
            lines += [f"- {change.action.capitalize()} {change.count} x {change.name} ({change.points:+} pts): "
                      f"{change.reason}" for change in review.changes]
            lines += ["", f"After these changes: **{review.proposed_total}/{review.points_limit} points**, legal."]
        elif review.changes_rejected:
            lines += ["", "I could not find changes that keep the army legal, so I have not suggested any."]
        else:
            lines += ["", "No changes suggested."]
        return "\n".join(lines)

    @staticmethod
    def format_result(result):
        # Show the list with a grounded reason per unit, and the validator's verdict rather than the LLM's.
        prefs = result.preferences
        lines = [f"**{prefs['faction']}, {prefs['points_limit']} points** ({prefs['play_style']})", ""]
        for pick in result.picks:
            name = f"[{pick.name}]({pick.source})" if pick.source else pick.name
            lines.append(f"- **{pick.count} x {name}** ({pick.points} pts): {pick.reason}")
        lines += ["", result.summary, "", f"**Total: {result.total_points}/{prefs['points_limit']} points**", ""]
        if result.is_legal:
            repairs = result.attempts - 1
            lines.append("Legal list" + (f" after {repairs} revision{'s' * (repairs > 1)}." if repairs else "."))
        else:
            lines += ["I could not make this list legal:", ""] + [f"- {error}" for error in result.errors]
        if result.auto_fixed:
            lines += ["", "Some units were dropped automatically to satisfy the rules."]
        if result.warnings:
            lines += [""] + [f"- {warning}" for warning in result.warnings]
        return "\n".join(lines)
