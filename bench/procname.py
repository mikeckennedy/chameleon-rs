"""
Names this process for Activity Monitor, `ps` and `top` (`chameleon-rs-bench`,
`chameleon-rs-race`, ...), so that on a machine running several projects' Python processes it
is clear which ones are ours. `setproctitle` is a dev tool (`make dev` installs it); without it
the name stays as it is. The benchmark and profiling scripts call this from their `__main__`
block; the test suites do the same in their conftest.py.
"""


def name_process(title: str) -> None:
    try:
        import setproctitle
    except ImportError:
        return
    setproctitle.setproctitle(title)
