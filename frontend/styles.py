# Shared appearance for the ArmySchmarmy interface.

PAGE_CSS = """
.nicegui-content { padding: 0; gap: 0; }
.app-layout, .panel-content, .message-input {
    background: #303436;
}
.app-layout {
    min-height: 100vh; align-items: stretch; color: #ece8df;
}
.app-panel { gap: 6px; padding: 9px; align-items: stretch; }
.panel-heading { min-height: 40px; align-items: center; }
.panel-footer { min-height: 76px; }
.app-panel.locked .q-btn,
.app-panel.locked .q-field { filter: grayscale(1); opacity: 0.4; }
.app-overlay { 
    position: absolute;
    inset: 0;
    background-color: rgba(0, 0, 0, 0.9);
    z-index: 5;
    }
.panel-content {
    width: 100%; flex: 1 1 auto; min-height: 300px;
    border-color: #777b79;
}
.app-panel .q-field__native, .app-panel .q-field__input { color: #ece8df; }
.app-panel .q-field__native::placeholder { color: #bcb9af; opacity: 1; }
.app-panel .q-field__control:before { border-color: #8a8f8f; }
.chat-placeholder { color: #888; padding: 6px; }
.unit-category { margin-top: 8px; padding-bottom: 2px; border-bottom: 1px solid #5a5f5f; color: #bcb9af;
                 font-size: 0.8rem; font-weight: bold; text-transform: uppercase; letter-spacing: 0.05em; }
.unit-category:first-child { margin-top: 0; }
.chat-area .q-scrollarea__content { width: 100%; padding: 0; gap: 0; }
.chat-bubble { max-width: 100%; min-width: 4rem; }
.chat-bubble .q-message-text { overflow-wrap: anywhere; }
.chat-bubble .q-message-text--received { color: #420D09; }
.chat-bubble .q-message-text-content--received { color: #fff; }
.chat-bubble .q-message-text-content--received a { color: #f2c46d; }
.bg-battle-selected { background: #E0E0E0 !important; }
.app-status { padding: 2px 9px; font-size: 12px; }
.build-button {
    position: relative; 
    z-index: 10;
    width: 120px; height: 120px; border-radius: 60px !important;
    border: 3px solid #d5b879;
    color: white; font-size: 16px; font-weight: bold; white-space: pre-line;
}
@media (min-width: 768px) {
    .build-button { position: absolute; left: 50%; top: 33%; transform: translate(-50%, -50%); z-index: 10; }
}
"""


def set_button_red(button):
    # Apply the shared button color so controls have a consistent appearance.
    button.style("background-color: #420D09 !important; color: white !important")


def set_toggle_selected_grey(toggle):
    # Override Quasar's selected color while preserving unselected buttons.
    toggle.props("toggle-color=battle-selected toggle-text-color=black")
