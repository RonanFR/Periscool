from math import cos, exp

import taipy.gui.builder as tgb
from taipy.gui import Gui

value = 10


def slider_moved(state):
    state.data = compute_data(state.value)


def compute_data(decay: int) -> list:
    return [cos(i / 6) * exp(-i * decay / 600) for i in range(100)]


data = compute_data(value)

# Markdown
##############
# page = """
# # Taipy *Getting Started*

# Value: <|{value}|text|>

# <|{value}|slider|on_change=slider_moved|>

# <|{data}|chart|>
# """

# TGB
##############
with tgb.Page() as page:
    with tgb.html("h1"):
        tgb.html(None, "Taipy ")
        tgb.html("em", "Getting Started")

    tgb.text(value="Value: {value}")
    tgb.slider(value="{value}", on_change=slider_moved)
    tgb.chart(data="{data}")


if __name__ == "__main__":
    Gui(page).run(title="Dynamic chart")
