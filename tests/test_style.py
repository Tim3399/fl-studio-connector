"""fl.style(): colour, name and sort by instrument group in the HIG "system" theme."""
import pytest

from test_fllink import fake as fake_fixture
from fllink import style
from fllink.bridge import FLError
from fake_fl import Plugin


def test_classify():
    assert style.classify("Kick 1") == "drums" and style.classify("Hi-Hat") == "drums"
    assert style.classify("808") == "bass" and style.classify("Sub Bass") == "bass"
    assert style.classify("Lead Vox") == "vocals" and style.classify("Bass Guitar") == "guitar"   # tie: last word
    assert style.classify("Vocal Reverb") == "vocals"          # an instrument word beats a return word
    assert style.classify("Reverb Bus") == "returns" and style.classify("Insert 7") is None
    assert style.classify("DR Something") == "drums"           # a tag decides when the words do not
    assert style.classify("SY Hook | Lead") == "vocals" and style.classify("BA Kick | 808") == "drums"   # rerun fixes
    assert style.styled_name("vocals", "SY Hook | Lead") == "VX Hook | Lead"
    assert style.classify("Insert 3", "Snare") == "drums"      # later names count when the first says nothing


def test_classify_group_before_bar():
    """Names from the live test (WHYK_Mix_v01): the part before "|" decides, then the whole name."""
    expect = {"Kick | 808": "drums", "Hook | Lead": "vocals", "Duet | Lead": "vocals", "Spoken | Lead": "vocals",
              "Perc | Bell": "drums", "Spoken | Echo": "vocals", "Verse | Lead": "vocals", "Chorus | Double": "vocals",
              "Choir | Pad": "vocals", "Bass | Sub": "bass", "FX | Riser": "fx", "Bus | Drums": "drums",
              "Reverb | Hall": "returns", "Insert 9 | 808": "bass"}
    assert {n: style.classify(n) for n in expect} == expect
    assert style.classify("Hook | Lead", "Synth", "Fruity Reeverb 2") == "vocals"   # track name before channel/plug-in


fake = fake_fixture


def _contrast(c, other):
    def lum(v):
        ch = [((v >> s) & 255) / 255 for s in (16, 8, 0)]
        ch = [x / 12.92 if x <= .04045 else ((x + .055) / 1.055) ** 2.4 for x in ch]
        return .2126 * ch[0] + .7152 * ch[1] + .0722 * ch[2]
    a, b = sorted((lum(c), lum(other)))
    return (b + .05) / (a + .05)


def test_theme_is_hig_system_dark():
    t = style.theme()
    assert t["name"] == "system" and len(t["groups"]) == 9
    colors = {g["group"]: g["color"] for g in t["groups"]}
    assert colors["drums"] == "#ff4245" and colors["keys"] == "#0091ff" and colors["returns"] == "#8e8e93"
    assert len(set(colors.values())) == 9 and len({g["tag"] for g in t["groups"]}) == 9
    for g in t["groups"]:                                     # dark labels reach WCAG AA (HIG Accessibility)
        assert _contrast(int(g["color"][1:], 16), 0) >= 4.5, g


def _song(fake):
    fake.names.update({1: "Vox", 2: "Snare", 3: "Reverb Bus"})
    fake.chan[:] = ["Voc", "Snr"]
    fake.pl[3] = "Drums"
    fake.routes = {(1, 3): .5, (1, 0): .8, (2, 0): .8, (3, 0): .8}
    fake.fx = {0: {}, 1: {0: fake.fx[2][0]}}                  # the limiter sits on the vocal


def test_plan_changes_nothing(fake):
    _song(fake)
    p = fake.fl.style()
    rows = {r["index"]: r for r in p["mixer"]}
    assert (rows[1]["group"], rows[1]["new_name"]) == ("vocals", "VX Vox")
    assert (rows[2]["group"], rows[2]["new_name"], rows[2]["color"]) == ("drums", "DR Snare", "#ff4245")
    assert rows[3]["group"] == "returns" and p["order"] == [2, 1, 3]
    assert p["playlist"] == [{"index": 3, "name": "Drums", "group": "drums", "new_name": "DR Drums", "color": "#ff4245"}]
    assert fake.names[1] == "Vox" and not fake.colors and fake.mixer_sel is None


def test_apply_sorts_colours_names(fake):
    _song(fake)
    p = fake.fl.style(apply=True)
    assert p["moves"] == [[2, 1]]
    assert [fake.names[i] for i in (1, 2, 3)] == ["DR Snare", "VX Vox", "RT Reverb Bus"]
    assert fake.fx[2][0].name == "Fruity Limiter" and 1 not in fake.fx          # the plug-in moved with its track
    assert (2, 3) in fake.routes and (1, 3) not in fake.routes and fake.targets == [2, 1]
    assert fake.colors["mixer", 1] == 0xFF4245 and fake.colors["mixer", 2] == 0xFF375F
    assert fake.colors["channel", 1] == 0xFF4245 and fake.colors["channel", 0] == 0xFF375F
    assert (fake.pl[3], fake.colors["playlist", 3]) == ("DR Drums", 0xFF4245)
    again = fake.fl.style(apply=True)                         # idempotent: no second tag, nothing to move
    assert again["moves"] == [] and fake.names[1] == "DR Snare"
    fake.fl.restore(p["snapshot"])                            # undo: labels first, then the order
    fake.fl.unsort_mixer(p["moves"])
    assert [fake.names[i] for i in (1, 2, 3)] == ["Vox", "Snare", "Reverb Bus"] and fake.fx[1][0].name == "Fruity Limiter"
    assert fake.pl[3] == "Drums" and fake.targets == [1, 2]


def test_overrides_and_no_sort(fake):
    _song(fake)
    p = fake.fl.style(apply=True, sort=False, rename=False, groups={"Vox": "synth", "Reverb Bus": None})
    assert "moves" not in p and fake.names[1] == "Vox" and fake.colors["mixer", 1] == 0xFFD600
    assert ("mixer", 3) not in fake.colors and fake.mixer_sel is None
    with pytest.raises(ValueError):
        fake.fl.style(groups={"Vox": "trumpets"})


def test_no_keyboard_no_move(fake):
    _song(fake)
    fake.keyboard = False
    with pytest.raises(FLError, match="keyboard"):
        fake.fl.style(apply=True)
    assert fake.names[1] == "Vox" and not fake.colors        # nothing half done


def test_sorting_warns_in_the_tap_window(fake, monkeypatch):
    """While FLLink presses Alt+arrow, FLLink Tap is in front with a hands-off warning, and the mixer gets the keys."""
    import json
    from fllink import tap
    _song(fake)
    last = fake.slots - 1
    fake.fx[0] = {last: Plugin("FLLink Tap")}
    seen, keys = [], fake.move_keys

    def move(steps):
        seen.append(json.loads((tap.folder() / "status.json").read_text(encoding="utf-8"))["busy"])
        return keys(steps)

    monkeypatch.setattr(fake.fl, "move_mixer_keys", move)
    fake.fl.style(apply=True)
    assert seen and seen[0]["keys"] is True and "mixer" in seen[0]["reason"] and seen[0]["until"] > seen[0]["since"]
    assert ("editor", 0, last) in fake.log                     # the window came to the front
    assert json.loads((tap.folder() / "status.json").read_text(encoding="utf-8"))["busy"] is None


def test_busy_nests_and_restores(fake):
    import json
    from fllink import tap
    read = lambda: json.loads((tap.folder() / "status.json").read_text(encoding="utf-8"))["busy"]
    with fake.fl.busy("Recording", seconds=10):
        with fake.fl.busy("Kurz", keys=True) as update:
            assert read()["reason"] == "Kurz" and read()["until"] is None and read()["keys"] is True
            update(seconds=5)
            assert read()["until"] - read()["since"] == 5
        assert read()["reason"] == "Recording" and read()["keys"] is False
    assert read() is None
