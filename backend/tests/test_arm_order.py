"""Arm order within paired rounds: randomised, balanced in pairs, reproducible."""

import numpy as np

from app.measure import a_first


def test_each_pair_of_rounds_has_one_of_each_order():
    for seed in range(50):
        for k in range(20):
            assert a_first(seed, 7, 2 * k) != a_first(seed, 7, 2 * k + 1)


def test_order_is_reproducible_and_depends_on_seed_and_stream():
    first = [a_first(1234, 3, i) for i in range(40)]
    assert first == [a_first(1234, 3, i) for i in range(40)]
    assert first != [a_first(1235, 3, i) for i in range(40)]
    assert first != [a_first(1234, 4, i) for i in range(40)]


def test_order_is_not_the_fixed_alternation():
    # Alternation would put A first on every even round. Randomised pairs put A
    # first on about half of them.
    starts = np.array([a_first(seed, 0, 2 * k) for seed in range(200) for k in range(20)])
    assert 0.45 < starts.mean() < 0.55


def test_order_is_independent_of_round_parity_pattern():
    # A periodic background process with period 2 rounds would always hit the same
    # arm under alternation; under randomised pairs it hits A on about half.
    seeds = range(400)
    hits_a = np.mean([a_first(seed, 1, 0) for seed in seeds])
    assert 0.4 < hits_a < 0.6


def test_negative_seed_is_accepted():
    assert a_first(-5, 0, 0) != a_first(-5, 0, 1)
