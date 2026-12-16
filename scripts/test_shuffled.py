#!/usr/bin/env python3
"""Test takımını karışık sırayla bir kez çalıştırır; sıraya bağlı testleri ve sızan iş parçacıklarını yakalar.

    python3 scripts/test_shuffled.py [tohum]

Sınıflar ve her sınıfın testleri karıştırılır (bir sınıfın testleri birlikte kalır, setUpClass bir kez
çalışsın). Tohum verilmezse rastgele seçilir ve yazdırılır: aynı sırayı yeniden üretmek için onu verin.
Bitince uygulamanın arka plan döngülerinden biri (otomatik mod, analiz, uyku engeli, günlük özeti) hâlâ
çalışıyorsa hata verir: bu döngüler modül genelindeki durumu okur ve başka testlerin sahtelerine dokunur.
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
    print(f"tohum / seed: {seed}", flush=True)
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
        print(f"sızan arka plan iş parçacıkları / leaked background threads: {leaked}", flush=True)
    print(f"tohum / seed: {seed}", flush=True)
    return 0 if result.wasSuccessful() and not leaked else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
