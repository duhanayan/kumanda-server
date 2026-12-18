#!/usr/bin/env python3
"""Runs the test suite once in shuffled order; catches order-dependent tests and leaked threads.

    python3 scripts/test_shuffled.py [seed]

Classes and the tests within each class are shuffled (a class's tests stay together so setUpClass runs
once). Without a seed, one is picked at random and printed: pass it to reproduce the same order.
Fails if one of the app's background loops (autopilot, analysis, sleep block, log summary) is still
running at the end: these loops read module-wide state and touch other tests' fakes.
"""
import os
import random
import sys
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(ROOT, "tests")
LEAKY_THREADS = {"autopilot", "analysis", "keep-awake", "log-summary"}


def flatten(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from flatten(t)
        else:
            yield t


def main(argv):
    seed = int(argv[1]) if len(argv) > 1 else random.SystemRandom().randrange(1_000_000)
    print(f"seed: {seed}", flush=True)
    rng = random.Random(seed)
    os.chdir(ROOT)
    loaded = unittest.TestLoader().discover(TESTS, top_level_dir=TESTS)
    groups = {}
    for t in flatten(loaded):
        groups.setdefault(type(t), []).append(t)
    classes = sorted(groups, key=lambda c: (c.__module__, c.__qualname__))
    rng.shuffle(classes)
    suite = unittest.TestSuite()
    for cls in classes:
        tests = groups[cls]
        rng.shuffle(tests)
        suite.addTests(tests)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    leaked = sorted(t.name for t in threading.enumerate() if t.name in LEAKY_THREADS)
    if leaked:
        print(f"leaked background threads: {leaked}", flush=True)
    print(f"seed: {seed}", flush=True)
    return 0 if result.wasSuccessful() and not leaked else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
