"""2026-10-06、会社PCの量子化違いをメニュー・探索・起動で取り違えない（D-080）。"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from r10 import loadsets as L
from r10.cli import cmd_loadsets
from r10.judge import server as srv
from r10.pet.app import Pet


FILES = {
    "Q4_K_M": "Qwen3.6-35B-A3B-Q4_K_M.gguf",
    "IQ2_S": "Qwen_Qwen3.6-35B-A3B-IQ2_S.gguf",
    "IQ1_M": "Qwen_Qwen3.6-35B-A3B-IQ1_M.gguf",
}


@pytest.fixture
def company_models(tmp_path):
    folder = tmp_path / "models" / "Qwen3.6-35B-A3B"
    folder.mkdir(parents=True)
    for name in (*FILES.values(), "mmproj-Qwen3.6-35B-A3B-BF16.gguf"):
        (folder / name).write_bytes(b"test-only-gguf")
    return srv.find_models([tmp_path / "models"])


@pytest.mark.parametrize("quantization,stem", [("Q4_K_M", "qwen36-35b"),
                                              ("IQ2_S", "qwen36-35b-iq2s"),
                                              ("IQ1_M", "qwen36-35b-iq1m")])
def test_each_preset_selects_the_exact_company_file(company_models, quantization, stem):
    for suffix in ("", "-fast", "-nocheck"):
        loadset = L.find(stem + suffix)
        model = loadset.resolve(reversed(company_models))
        assert model.path.name == FILES[quantization]
        assert model.mmproj.name == "mmproj-Qwen3.6-35B-A3B-BF16.gguf"
        assert loadset.server(model).command(Path("llama-server.exe"), model)[2] == str(model.path)


def test_missing_quantization_does_not_select_another_file(company_models):
    iq_only = [model for model in company_models if "IQ1_M" in model.name]
    assert L.find("qwen36-35b-fast").resolve(iq_only) is None
    assert L.find("qwen36-35b-iq2s-fast").resolve(iq_only) is None
    assert L.find("qwen36-35b-iq1m-fast").resolve(iq_only).path.name == FILES["IQ1_M"]
    no_eyes = [srv.Model(model.path, None) for model in iq_only]
    assert L.find("qwen36-35b-iq1m-fast").resolve(no_eyes) is None


@pytest.mark.parametrize("name", ["Qwen_Qwen3.6-35B-A3B-IQ1_S.gguf",
                                   "Qwen_Qwen3.6-35B-A3B-IQ1_M_EXTRA.gguf",
                                   "Qwen_Qwen3.8-35B-A3B-IQ1_M.gguf"])
def test_nearby_names_do_not_match_the_selected_quantization(tmp_path, name):
    candidate = srv.Model(tmp_path / name, tmp_path / "mmproj.gguf")
    assert L.find("qwen36-35b-iq1m").resolve([candidate]) is None


def test_case_and_split_suffix_are_supported():
    loadset = L.find("qwen36-35b-iq1m")
    assert loadset.matches("qwen_qwen3.6-35b-a3b-iq1_m.gguf")
    assert loadset.matches("Qwen_Qwen3.6-35B-A3B-IQ1_M-00001-of-00002.gguf")


def test_old_model_path_restores_its_quantization(company_models):
    for model in company_models:
        selected = L.default_for(str(model.path), L.BUILTIN)
        assert selected.resolve(company_models).path == model.path


def test_old_custom_loadsets_without_quantization_still_match(company_models):
    custom = L.LoadSet.of({"id": "old-custom", "model": "Qwen3.6-35B-A3B"})
    assert custom.resolve(company_models) in company_models
    assert custom.quantization == "" and custom.menu_group == ""


def test_switching_quantization_changes_the_startup_signature(company_models, tmp_path, monkeypatch):
    commands = []
    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.setattr(srv, "find_exe", lambda: Path("llama-server.exe"))
    monkeypatch.setattr(srv.subprocess, "Popen", lambda command, **_k:
                        commands.append(command) or SimpleNamespace(pid=7, poll=lambda: None))
    q4 = L.find("qwen36-35b-fast")
    iq1 = L.find("qwen36-35b-iq1m-fast")
    server = q4.server(q4.resolve(company_models))
    server.start()
    assert server._same_start()
    changed = iq1.server(iq1.resolve(company_models))
    assert not changed._same_start()
    changed.start()
    assert commands[-1][commands[-1].index("-m") + 1].endswith(FILES["IQ1_M"])
    assert "-ub" in commands[-1] and "--fit" in commands[-1]


class MenuPet:
    hidden = busy = benching = dreaming = paused = step_mode = False
    brain = object()
    teaching = None
    prefs = SimpleNamespace(preview=1.2, steplog=True)

    def __init__(self, models):
        self.found = models
        self.loadset = L.find("qwen36-35b-iq1m-fast")
        self.selected = []

    def models(self): return self.found
    def loadsets(self): return [loadset for loadset in L.BUILTIN if loadset.pet_compatible]
    def post(self, fn): fn()
    def switch_loadset(self, ls): self.selected.append(ls)
    def __getattr__(self, _name): return lambda *_a, **_k: None


@pytest.mark.parametrize("tray", [False, True])
def test_both_pet_menus_group_quantization_then_presets(company_models, tray):
    pet = MenuPet(company_models)
    items = Pet.menu_items(pet, tray=tray)
    head = next(item for item in items if item.label.startswith("頭（ロードセット）"))
    groups = [item for item in head.children if item.label.startswith("Qwen3.6-35B-A3B ")]
    assert len(groups) == 3 and all(group.enabled for group in groups)
    for group in groups:
        assert [item.label for item in group.children] == ["標準", "速さ優先", "確かめなし"]
        quantization = group.label.split()[-1]
        group.children[1].action()
        assert pet.selected[-1].resolve(company_models).path.name == FILES[quantization]
    iq1 = next(group for group in groups if group.label.endswith("IQ1_M"))
    assert iq1.checked and iq1.children[1].checked
    assert not any(item.label.startswith("Jev") for item in head.children)


def test_busy_or_missing_models_cannot_be_selected(company_models):
    pet = MenuPet([model for model in company_models if "IQ1_M" in model.name])
    head = next(item for item in Pet.menu_items(pet, tray=False)
                if item.label.startswith("頭（ロードセット）"))
    for group in (item for item in head.children if item.children):
        if "IQ1_M" in group.label:
            assert group.enabled
        else:
            assert not group.enabled and "モデルがありません" in group.label
    pet.busy = True
    head = next(item for item in Pet.menu_items(pet, tray=False)
                if item.label.startswith("頭（ロードセット）"))
    assert all(not child.enabled for group in head.children for child in group.children)


def test_iq_presets_do_not_inherit_q4_measured_margins(company_models):
    q4 = L.find("qwen36-35b-fast")
    assert q4.finished_margin == .5 and L.recommended(L.BUILTIN).id == q4.id
    for short in ("iq1m", "iq2s"):
        iq = L.find(f"qwen36-35b-{short}-fast")
        assert iq.server_args() == q4.server_args() and iq.shown == q4.shown
        assert iq.finished_margin == 2.0 and "未測定" in iq.note


def test_cli_reports_each_file_without_reading_user_preferences(company_models, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(srv, "find_models", lambda: company_models)
    assert cmd_loadsets(SimpleNamespace(workspace=tmp_path)) == 0
    output = capsys.readouterr().out
    for name in FILES.values():
        assert output.count("モデル: " + name) == 3


def test_missing_model_message_identifies_the_quantization(company_models, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(srv, "find_models", lambda: [m for m in company_models if "Q4_K_M" in m.name])
    cmd_loadsets(SimpleNamespace(workspace=tmp_path))
    output = capsys.readouterr().out
    assert "Qwen3.6-35B-A3B IQ1_M が見つかりません" in output
    assert "Qwen3.6-35B-A3B IQ2_S が見つかりません" in output


def test_a_custom_preset_keeps_its_distinguishable_menu_name(company_models):
    pet = MenuPet(company_models)
    custom = L.LoadSet.of({**L.find("qwen36-35b-fast").as_json(),
                          "id": "my-qwen", "name": "自分の画像サイズ"})
    original = pet.loadsets()
    pet.loadsets = lambda: [*original, custom]
    head = next(item for item in Pet.menu_items(pet, tray=False)
                if item.label.startswith("頭（ロードセット）"))
    group = next(item for item in head.children if item.label.endswith("Q4_K_M"))
    assert group.children[-1].label == "自分の画像サイズ"
    group.children[-1].action()
    assert pet.selected[-1].id == "my-qwen"
