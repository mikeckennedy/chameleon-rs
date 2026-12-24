"""
Names this process for Activity Monitor, `ps` and `top`, so that on a machine running several
projects' Python processes it is clear which ones are ours. `setproctitle` is a dev tool
(`make dev` installs it); without it the name stays as it is.
"""


def name_process(title: str) -> None:
    try:
        import setproctitle
    except ImportError:
        return
    setproctitle.setproctitle(title)
