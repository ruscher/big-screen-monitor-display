"""tools/soak.py: the leak verdict (the long run itself is the weekly Soak workflow)."""

import importlib.util
import os
import re

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
spec = importlib.util.spec_from_file_location("soak", os.path.join(ROOT, "tools", "soak.py"))
soak = importlib.util.module_from_spec(spec)
spec.loader.exec_module(soak)


def series(rss, fds=10, threads=11, step=60):
    return [(i * step, value, fds, threads) for i, value in enumerate(rss)]


def test_slope_in_units_per_hour():
    assert soak.slope_per_hour([(0, 100), (1800, 101), (3600, 102)]) == 2.0
    assert soak.slope_per_hour([(0, 5), (60, 5)]) == 0.0


def test_warm_up_then_plateau_passes():
    """The measured shape: fast growth while themes load, then flat (10-minute local run)."""
    rss = [104, 149, 167, 175, 177] + [179.2] * 60 + [179.3] * 55
    report = soak.verdict(series(rss), 5.0, 3, 2)
    assert report["ok"] and not report["inconclusive"] and report["rss_slope_mb_per_hour"] < 1


def test_steady_growth_fails():
    rss = [150 + i * 0.5 for i in range(120)]              # +30 MB/h, never settles
    report = soak.verdict(series(rss), 5.0, 3, 2)
    assert not report["ok"] and "memory grows" in report["problems"][0]


def test_descriptor_and_thread_growth_fail():
    samples = [(i * 60, 150.0, 10 + i, 11 + i) for i in range(20)]
    problems = soak.verdict(samples, 5.0, 3, 2)["problems"]
    assert any("open files" in p for p in problems) and any("threads" in p for p in problems)


def test_a_run_shorter_than_one_theme_cycle_is_inconclusive():
    """The first CI run (12 min, 5 min per theme) only met 3 of the 7 themes: each
    first load looked like growth. Before a full cycle nothing is judged."""
    rss = [77.5 + i for i in range(48)]                     # new themes still loading
    report = soak.verdict(series(rss, step=15), 5.0, 3, 2, warm_up=7 * 300)
    assert report["inconclusive"] and report["ok"] and not report["problems"]


def cycle_samples(minutes, per_theme=300, every=15):
    """No leak: memory, descriptors and threads depend on the theme alone."""
    rss = [170, 175, 185, 172, 178, 190, 195]
    themes = [(t, t // per_theme % 7) for t in range(every, int(minutes * 60) + 1, every)]
    return [(t, float(rss[theme]), 10 + theme, 11 + theme) for t, theme in themes]


@pytest.mark.parametrize("minutes", [40, 60, 65, 70])
def test_second_theme_cycle_judges_nothing(minutes):
    report = soak.verdict(cycle_samples(minutes), 5.0, 3, 2, warm_up=7 * 300)
    assert report["inconclusive"] and report["ok"] and not report["problems"], report


@pytest.mark.parametrize("minutes", [72, 90, 120])
def test_overlapping_cycle_windows_judge_nothing(minutes):
    """The 2026-12-27 weekly shape: 7 themes x 5 min, judged hour shorter than
    two 35-minute cycles, so the baseline and final medians overlapped and a
    ~3.5 MB drift read as 8.2 MB/h. That window must judge nothing."""
    report = soak.verdict(cycle_samples(minutes), 5.0, 3, 2, warm_up=7 * 300)
    assert report["inconclusive"] and report["ok"] and not report["problems"], report


@pytest.mark.parametrize("minutes", [150, 180])
def test_two_disjoint_cycles_are_judged(minutes):
    report = soak.verdict(cycle_samples(minutes), 5.0, 3, 2, warm_up=7 * 300)
    assert not report["inconclusive"] and report["ok"], report


def test_documented_quick_check_judges():
    """The local command line of the docstring fits two disjoint cycles."""
    minutes, per_theme = re.search(r"--minutes (\d+) --per-theme (\d+)", soak.__doc__).groups()
    samples = cycle_samples(int(minutes), int(per_theme), 10)
    assert not soak.verdict(samples, 5.0, 3, 2, warm_up=len(soak.THEMES) * int(per_theme))["inconclusive"]


def test_after_the_warm_up_the_plateau_is_judged():
    warm = [100 + i * 2 for i in range(35)]                 # 35 min loading the themes
    rss = warm + [170.0] * 120                              # then flat for 120 min
    report = soak.verdict(series(rss), 5.0, 3, 2, warm_up=35 * 60)
    assert report["ok"] and not report["inconclusive"] and report["judged_from_s"] >= 35 * 60


def weekly_samples(rss_at):
    """The weekly CI shape: 8 themes x 2 min, sampled every 15 s for 2 h."""
    return [(i * 15, rss_at(i * 15), 10, 11) for i in range(481)]


def test_theme_cycle_is_not_growth():
    """Each theme has its own footprint: the judged window starts and ends on
    different themes, so endpoints and a plain regression read the cycle as a
    leak. Medians over a full cycle at each end must not."""
    rss_by_theme = [170, 175, 185, 172, 178, 190, 195, 180]
    samples = weekly_samples(lambda t: float(rss_by_theme[(t // 120) % 8]))
    report = soak.verdict(samples, 5.0, 3, 2, warm_up=8 * 120)
    assert report["ok"] and not report["inconclusive"] and not report["problems"], report


def test_allocator_step_is_not_a_leak():
    """The 2026-12-27 shape: plateau, then one ~3 MB allocator step when a
    heavy theme returns. The extrapolated slope passes 5 MB/h, but the median
    growth stays within one step and must pass."""
    samples = weekly_samples(lambda t: 180.8 if t < 100 * 60 else 184.7)
    report = soak.verdict(samples, 5.0, 3, 2, warm_up=8 * 120)
    assert report["rss_slope_mb_per_hour"] > 5.0, report
    assert report["ok"] and not report["problems"], report


def test_growth_across_cycles_still_fails():
    """A real leak lifts every cycle: +10 MB/h on top of the theme cycle."""
    samples = weekly_samples(lambda t: 170.0 + 10 * t / 3600)
    report = soak.verdict(samples, 5.0, 3, 2, warm_up=8 * 120)
    assert not report["ok"] and any("memory grows" in p for p in report["problems"]), report
