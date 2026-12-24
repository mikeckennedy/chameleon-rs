"""Counts and judges the sanitizers' report files for `sanitize.sh`: exit status 1 for any report
but a leak with none of our frames in its stack."""

import collections
import re
import sys
from pathlib import Path

KIND = re.compile(
    r'WARNING: ThreadSanitizer: ([^(\n]+)|ERROR: AddressSanitizer: (\S+)|^((?:Direct|Indirect) leak) of |(LeakSanitizer has encountered a fatal error)',
    re.MULTILINE,
)

text = '\n'.join(Path(name).read_text(errors='replace') for name in sys.argv[1:] if Path(name).is_file())
total, others = 0, 0
bad: collections.Counter[str] = collections.Counter()
for report in re.split(r'={18}|\n\n(?=Direct leak|Indirect leak)', text):
    kind = KIND.search(report)
    if not kind:
        continue
    total += 1
    # The first stack: what went wrong or was allocated there.
    frames = re.findall(r'^\s+#\d+ 0x\w+ in (.+)|^\s+#\d+ (.+)', report, re.MULTILINE)
    names = [(a or b)[:110] for a, b in frames]
    ours = [name for name in names if 'chameleon' in name]
    if 'leak' in kind[0] and not ours:
        others += 1
        continue
    bad[next(g for g in kind.groups() if g).strip() + ': ' + ' < '.join(ours[:3] or names[:4])] += 1
print(f'sanitize: {total} reports, {others} of them leaks with none of our frames')
for name, count in bad.most_common(40):
    print(f'{count:6} {name}')
sys.exit(1 if bad else 0)
