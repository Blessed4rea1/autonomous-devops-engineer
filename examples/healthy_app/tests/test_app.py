import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from app import available


def test_available():
    assert available("widget") and not available("gadget") and not available("nope")
