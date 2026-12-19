from fllink import score


def test_recent_file_wins_over_folder_search(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    recent = elsewhere / "WHYK_Mix_v01.flp"
    recent.write_bytes(b"")
    projects = tmp_path / "Projects"
    projects.mkdir()
    (projects / "Other.flp").write_bytes(b"")
    title = "WHYK_Mix_v01.flp - FL Studio 2026"
    assert score.find_project(title, [projects], [projects / "Other.flp", recent]) == recent


def test_falls_back_to_folders(tmp_path):
    (tmp_path / "Song.flp").write_bytes(b"")
    assert score.find_project("Song.flp - FL Studio 2026", [tmp_path], []) == tmp_path / "Song.flp"
    assert score.find_project("FL Studio 2026", [tmp_path], []) is None
