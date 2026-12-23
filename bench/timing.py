"""How the micro-benchmarks time a render."""

import statistics
import timeit


def per_unit(fn, units: int, repeat: int = 7) -> tuple[float, float]:
    """(min, median) nanoseconds per unit over `repeat` timeit repeats."""
    number, _ = timeit.Timer(fn).autorange()
    times = [t / number / units * 1e9 for t in timeit.repeat(fn, number=number, repeat=repeat)]
    return min(times), statistics.median(times)
