import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from app import fetch_with_retry


def test_stable():
    assert 1 + 1 == 2


def test_sometimes():
    assert fetch_with_retry()
