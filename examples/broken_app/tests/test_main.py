import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from main import render


def test_render():
    assert "widget" in render([["widget", 3]])
