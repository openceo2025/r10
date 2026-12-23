"""テストのあいだは、この PC の「押す場所の手伝い」の設定（D-095）を見ない。

設定が lead の PC でテストを回すと、投稿の手順を通すテストが本物のモデルを起こしてしまう。
"""

import pytest


@pytest.fixture(autouse=True)
def no_click_model(monkeypatch):
    monkeypatch.setenv("R10_CLICK_MODEL", "off")
