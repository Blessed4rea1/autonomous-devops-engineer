from tabulate import tabulate  # dependency missing from requirements.txt


def render(rows):
    return tabulate(rows, headers=["name", "qty"])
