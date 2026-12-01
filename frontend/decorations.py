# CSS-drawn metal plates, exposed wires, and occasional sparks.

from nicegui import ui


DECORATION_CSS = """
.app-layout { background: #303436; }
.app-layout .panel-content {
    position: relative;
    background: #303436;
}
/* Rivets sit over each panel border without intercepting clicks. */
.app-layout .panel-content::before {
    content: '';
    position: absolute;
    inset: 1px;
    z-index: 3;
    pointer-events: none;
    opacity: .6;
    --rivet: radial-gradient(circle at 5px 5px, #9a9d9b 0, #626866 1px, #1b1e1e 3px, transparent 4px);
    background-size: 10px 10px;
    background-repeat: no-repeat;
}
.app-layout .app-panel { position: relative; z-index: 1; }
.wire-layer {
    position: fixed;
    inset: 0;
    z-index: 7001;
    overflow: hidden;
    pointer-events: none;
}
.wire-layer.wire-locked { filter: brightness(.1); }
.spark-layer {
    position: fixed;
    inset: 0;
    z-index: 7000;
    overflow: hidden;
    pointer-events: none;
}
.spark {
    position: absolute;
    top: -12px;
    width: 2px;
    height: 7px;
    border-radius: 50%;
    background: #f6bc71;
    box-shadow: 0 0 6px #e47c36;
    opacity: 0;
    animation: spark-fall 12s linear infinite;
}
.spark:nth-child(1) { left: 15%; animation-duration: 17s; animation-delay: 1s; }
.spark:nth-child(2) { left: 37%; animation-duration: 29s; animation-delay: 5s; }
.spark:nth-child(3) { left: 63%; animation-duration: 41s; animation-delay: 8s; }
.spark:nth-child(4) { left: 86%; animation-duration: 23s; animation-delay: 3s; }
.spark:nth-child(5) { left: 52%; animation-duration: 53s; animation-delay: 10s; }
.exposed-wire {
    position: absolute;
    width: 7px;
    height: 95px;
    top: -30px;
    border-radius: 4px;
    background: linear-gradient(90deg, #111315, #555b5d 40%, #191c1d 75%);
    box-shadow: 2px 2px 4px #000a;
    transform-origin: top center;
}
.exposed-wire::after {
    content: '';
    position: absolute;
    top: 100%;
    left: 1px;
    width: 5px;
    height: 11px;
    background: repeating-linear-gradient(90deg, #7a3e27 0 1px, #c68a55 1px 2px);
    border-radius: 0 0 3px 3px;
}
.wire-top-a {
    left: 24%; transform: rotate(10deg);
    background: linear-gradient(90deg, #17191a, #676d6e 45%, #222526);
    border-radius: 45% 55% 40% 60%;
}
.wire-top-b {
    left: 26%; height: 75px; transform: rotate(-12deg);
    background: linear-gradient(90deg, #3c1010, #a43c32 40%, #49110e 75%);
}
.wire-top-c {
    left: auto; right: 14px; width: 8px; height: 82px; transform: rotate(8deg);
    background: linear-gradient(90deg, #1b354b, #5c8aa9 45%, #213f55);
    border-radius: 45% 55% 40% 60%;
}
.wire-left {
    left: 0; top: 35%; height: 16px; transform: rotate(-85deg);
    background: linear-gradient(90deg, #3c1010, #a43c32 40%, #49110e 75%);
}
.wire-right {
    left: 100%; top: 55%; height: 16px; transform: rotate(85deg);
    background: linear-gradient(90deg, #142735, #51758c 40%, #1b3343 75%);
}
.wire-frayed {
    position: absolute;
    right: -4px;
    top: 42%;
    width: 48px;
    height: 22px;
    border-bottom: 6px solid #343839;
    border-radius: 0 0 55% 40%;
    transform: rotate(-8deg);
    filter: drop-shadow(1px 2px 2px #000);
}
.wire-frayed::after {
    content: '';
    position: absolute;
    left: -13px;
    bottom: -8px;
    width: 16px;
    height: 12px;
    background: repeating-linear-gradient(0deg, #bd875d 0 1px, transparent 1px 3px);
    clip-path: polygon(0 0, 100% 25%, 100% 75%, 0 100%, 30% 50%);
}
.wire-top-frayed {
    position: absolute;
    top: -25px;
    left: calc(26% + 32px);
    width: 25px;
    height: 85px;
    border-left: 6px solid #365f7d;
    border-bottom: 6px solid #365f7d;
    border-radius: 0 0 0 18px;
    transform: rotate(-6deg);
    filter: drop-shadow(1px 2px 2px #000);
}
.wire-top-frayed::after {
    content: '';
    position: absolute;
    right: -12px;
    bottom: -8px;
    width: 15px;
    height: 11px;
    background: repeating-linear-gradient(0deg, #bd875d 0 1px, transparent 1px 3px);
    clip-path: polygon(0 25%, 100% 0, 75% 50%, 100% 100%, 0 75%);
}
@keyframes spark-fall {
    0% { opacity: 0; transform: translate(0, 0); }
    1% { opacity: .8; }
    6%, 100% { opacity: 0; transform: translate(25px, 45vh); }
}
@media (prefers-reduced-motion: reduce) {
    .spark { animation: none; }
}
"""


def rivet_css():
    # Distribute rivets evenly on each edge; corners are included only once.
    positions = []
    for offset in range(0, 101, 10):
        positions.extend((f"{offset}% 0%", f"{offset}% 100%"))
    for offset in range(10, 100, 10):
        positions.extend((f"0% {offset}%", f"100% {offset}%"))
    images = ", ".join(["var(--rivet)"] * len(positions))
    coordinates = ", ".join(positions)
    return f".app-layout .panel-content::before {{ background-image: {images}; background-position: {coordinates}; }}"


def add_decorations():
    # Keep the decoration independent of the interactive page components.
    ui.add_css(DECORATION_CSS)
    ui.add_css(rivet_css())
    with ui.element("div").classes("spark-layer").props('aria-hidden="true"'):
        for _ in range(5):
            ui.element("span").classes("spark")
    with ui.element("div").classes("wire-layer wire-locked").props('aria-hidden="true"') as wires:
        for wire in ("wire-top-a", "wire-top-b", "wire-top-c", "wire-left", "wire-right"):
            ui.element("span").classes(f"exposed-wire {wire}")
        ui.element("span").classes("wire-frayed")
        ui.element("span").classes("wire-top-frayed")
    return wires
