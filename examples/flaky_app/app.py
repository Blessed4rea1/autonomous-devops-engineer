import random


def fetch_with_retry():
    # Simulates a race / network-dependent call that fails ~50% of the time.
    return random.random() > 0.5
