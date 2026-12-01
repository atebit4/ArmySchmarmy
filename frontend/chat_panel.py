# Chat controls and their behavior.

from nicegui import ui

from frontend.styles import set_button_red


class ChatPanel:
    # Own the chat widgets so messaging stays separate from army editing.

    def __init__(self):
        # Build a locked chat panel so it is ready when the page starts.
        self.is_unlocked = False
        with ui.column().classes("flex-1 min-w-0 app-panel locked") as self.panel:
            with ui.row().classes("w-full panel-heading"):
                ui.label("Army Assistant").style(
                    "font-size: 1.2rem; font-weight: bold;"
                ).classes("translate-x-1")
            with ui.scroll_area().classes("panel-content border chat-area") as self.scroll_area:
                with ui.column().classes("w-full p-2"):
                    self.placeholder = ui.label("Chat messages will appear here.").classes("chat-placeholder")
                    self.history = ui.column().classes("w-full")
            self.scroll_area.on("click", self.focus_input)
            with ui.row().classes("w-full no-wrap panel-footer"):
                self.message_input = ui.input(placeholder="Describe your army...").classes("flex-1 message-input")
                self.message_input.disable()
                self.message_input.on("keydown.enter", self.send_message)
                self.send_button = ui.button("Send", on_click=self.send_message)
                set_button_red(self.send_button)
                self.send_button.disable()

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

    def add_message(self, text, *, sent):
        # Keep outgoing and incoming messages on their respective sides.
        self.placeholder.visible = False
        with self.history:
            alignment = "justify-end" if sent else "justify-start"
            with ui.row().classes(f"w-full {alignment}"):
                ui.chat_message(text, name="You" if sent else "Machine Spirit", sent=sent).classes("chat-bubble")
        self.scroll_area.scroll_to(percent=1.0)

    def send_message(self):
        # Display a submitted message so the user can see the conversation.
        message = self.message_input.value.strip()
        if message:
            self.add_message(message, sent=True)
            self.message_input.value = ""
            self.add_message("I can help you build your army.", sent=False)
            ui.notify("AI chat is not connected yet.", position="bottom", timeout=5000)
