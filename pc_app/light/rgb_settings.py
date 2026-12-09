"""Persistent PC-local permissions; enabling an input never starts a stream."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import NamedTemporaryFile


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('Duplicate RGB preference fields.')
    return result


class RgbSettings:
    def __init__(self, path: Path | None, *, sdk=False, e131=False):
        self.path = path
        self.sdk, self.e131 = sdk, e131
        self.saved = False
        self.error = None
        if path is None:
            return
        try:
            with path.open('rb') as source:
                raw = source.read(2049)
            if len(raw) > 2048:
                raise ValueError('Oversized RGB preferences.')
            data = json.loads(raw, object_pairs_hook=_unique)
            if (not isinstance(data, dict) or data.keys() != {'version', 'sdk', 'e131'}
                    or type(data['version']) is not int or data['version'] != 1
                    or type(data['sdk']) is not bool or type(data['e131']) is not bool):
                raise ValueError('Invalid RGB preferences.')
            self.sdk, self.e131, self.saved = data['sdk'], data['e131'], True
        except FileNotFoundError:
            pass  # Legacy command-line permissions apply until the first GUI save.
        except (OSError, ValueError, RecursionError):
            # An old logon task's launch flags cannot bypass a damaged saved policy.
            self.sdk = self.e131 = False
            self.error = 'Не вдалося прочитати дозволи OpenRGB. Перевірте та збережіть їх знову.'

    def snapshot(self):
        return dict(sdk=self.sdk, e131=self.e131, saved=self.saved, error=self.error)

    def save(self, sdk, e131):
        if type(sdk) is not bool or type(e131) is not bool:
            raise ValueError('Expected boolean OpenRGB permissions.')
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = None
            try:
                with NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent,
                                        delete=False) as output:
                    temporary = Path(output.name)
                    json.dump(dict(version=1, sdk=sdk, e131=e131), output)
                temporary.replace(self.path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        self.sdk, self.e131, self.saved, self.error = sdk, e131, True, None
