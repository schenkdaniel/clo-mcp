"""Garment recipes, and the builder that puts them into CLO.

The fake here models what the builder depends on and what went wrong on the
real thing: a refused shape returns -1 and creates nothing, placement is by
percentage up a body part, and a garment cut too loose ends up on the floor.
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest

from clo_mcp.building import Builder, history, journal_read, vocabulary
from clo_mcp.client import BridgeClient, BridgeError
from clo_mcp.garments import (
    ALIASES, RECIPES, Body, Edge, Garment, Piece, Placement, Seam, draft,
    garment_from_dict, resolve_style,
)
from clo_mcp.operations import Session

SURFACE = {
    "pattern_api": [
        "GetPatternCount", "GetPatternOutlinePoints", "GetPatternLineInfo",
        "GetPatternPieceName", "CreatePatternWithPoints", "DeletePatternPiece",
        "AddSeamlinePairGroup", "GetArrangementList", "SetArrangement",
        "SetArrangementPosition", "GetArrangementOfPattern",
        "SetPatternPieceName", "SetPatternPieceElastic",
        "SetPatternPieceElasticStrengthRatio", "SetPatternHide3D",
        "SetArrangementShapeStyle", "AddSeamlinePairGroupPartial",
        "CreateInternalShapeWithPoints", "SetPatternLayer",
        "GetSeamlinePairGroupListInPattern",
    ],
    "export_api": ["ExportZPrjW"],
    "import_api": ["ImportFileW"],
    "utility_api": ["Simulate", "GetCLOVersion", "SetZoomView",
                    "GetAvatarMeasurements", "SetCamViewPoint",
                    "GetCLOAssetFolderPath"],
    "fabric_api": ["AddFabricW", "AssignFabricToPattern"],
}
POINTS = ["Body_Front_Center_5", "Body_Back_Center_5", "Leg_Front_L",
          "Leg_Front_R", "Leg_Back_L", "Leg_Back_R", "Arm_Outside_1_L",
          "Arm_Outside_1_R"]
HEEL = 113.0


class FakeBody(BridgeClient):
    """Enough of CLO to create, sew, place and drape."""

    def __init__(self, avatar=True, refuse=None, falls=False):
        super().__init__(state_file="(fake)")
        self.avatar = avatar
        self.refuse = refuse            # name of... the nth created piece to refuse
        self.falls = falls
        self.pieces = []                # dicts: points, name, arr, pos, hidden
        self.seams = []
        self.partial = []
        self.inner = {}
        self.patch_seams = []
        self.elastic = []
        self.created = 0
        self.simulated = 0
        self.cam = None
        self.saved = []

    def available(self):
        return True

    def request(self, op, params=None, timeout=None):
        params = params or {}
        if op == "probe":
            return {"version": "11.0.1", "surface": SURFACE, "function_count": 30}
        if op == "ping":
            return {"protocol": 2, "ops": ["exec", "call"], "ticks": 1}
        if op == "call":
            try:
                return self._call(params["function"], params.get("args") or [])
            except (IndexError, KeyError) as exc:
                raise BridgeError(repr(exc)) from exc
        if op == "batch":
            out = []
            for i, c in enumerate(params.get("calls") or []):
                try:
                    out.append({"i": i, "ok": True, "result": self._call(
                        c["function"], c.get("args") or [])})
                except Exception as exc:  # the real bridge reports, not raises
                    out.append({"i": i, "ok": False, "error": str(exc)})
            return {"results": out, "completed": len(out), "requested": len(out)}
        if op == "exec":
            return {"garment": self._box(), "avatar":
                    [-600.0, 0.0, -160.0, 600.0, 1755.0 + HEEL, 115.0]
                    if self.avatar else None}
        raise AssertionError(op)

    def _box(self):
        shown = [p for p in self.pieces if not p["hidden"]]
        if not shown:
            return None
        lo, hi = [], []
        for p in shown:
            ys = [q[1] for q in p["points"]]
            height = max(ys) - min(ys)
            if self.falls and self.simulated:
                centre = height / 2.0
            else:
                # 0% is the crotch, 100% is 580 mm above it, like the torso.
                centre = 841.0 + HEEL + 5.8 * p["pos"][1]
            lo.append(centre - height / 2.0)
            hi.append(centre + height / 2.0)
        return [-150.0, min(lo), -100.0, 150.0, max(hi), 100.0]

    def _call(self, fn, a):
        if fn == "GetPatternCount":
            return len(self.pieces)
        if fn == "GetCLOVersion":
            return "11.0.1"
        if fn == "CreatePatternWithPoints":
            self.created += 1
            if self.refuse == self.created:
                return -1
            self.pieces.append({"points": [list(q) for q in a[0]], "name": "",
                                "arr": None, "pos": [50, 15, 50], "hidden": False})
            return len(self.pieces) - 1
        if fn == "DeletePatternPiece":
            del self.pieces[int(a[0])]
            return None
        if fn == "GetPatternLineInfo":
            pts = self.pieces[int(a[0])]["points"]
            return json.dumps({"lineCount": sum(1 for q in pts if q[2] == 0),
                               "lines": []})
        if fn == "GetPatternOutlinePoints":
            return [q[:2] for q in self.pieces[int(a[0])]["points"]]
        if fn == "GetPatternPieceName":
            return self.pieces[int(a[0])]["name"]
        if fn == "SetPatternPieceName":
            self.pieces[int(a[0])]["name"] = a[1]
            return None
        if fn == "GetSeamlinePairGroupListInPattern":
            return []
        if fn == "AddSeamlinePairGroupPartial":
            pa, la, s0, s1, da, pb, lb, t0, t1, db = a
            assert 0.0 <= s0 < s1 <= 1.0
            self.partial.append((pa, la, round(s0, 3), round(s1, 3), pb, lb))
            return 0               # success is zero, which is falsy
        if fn == "CreateInternalShapeWithPoints":
            self.inner.setdefault(int(a[0]), []).append(a[1])
            return len(self.inner[int(a[0])]) - 1
        if fn == "SetPatternLayer":
            self.pieces[int(a[0])]["layer"] = a[1]
            return None
        if fn == "AddSeamlinePairGroup" and len(a) == 7:
            self.patch_seams.append(tuple(a))
            return True
        if fn == "AddSeamlinePairGroup":
            pa, la, pb, lb, da, db = a
            if max(pa, pb) >= len(self.pieces):
                return False
            self.seams.append((pa, la, pb, lb, da, db))
            return True
        if fn == "GetArrangementList":
            if not self.avatar:
                return []
            return [{"ArrangementIndex": str(i), "ArrangementName": n}
                    for i, n in enumerate(POINTS)]
        if fn == "SetArrangement":
            p = self.pieces[int(a[0])]
            p["arr"] = POINTS[int(a[1])]
            p["pos"] = [50 if "Front" in p["arr"] else 0, 15, 50]
            return None
        if fn == "SetArrangementPosition":
            assert all(isinstance(v, int) for v in a), "takes ints only"
            self.pieces[int(a[0])]["pos"] = [a[1], a[2], a[3]]
            return None
        if fn == "GetArrangementOfPattern":
            p = self.pieces[int(a[0])]
            return {"ArrangementName": p["arr"],
                    "ArrangementOffsetX": str(p["pos"][0]),
                    "ArrangementOffsetY": str(p["pos"][1])}
        if fn == "SetArrangementShapeStyle":
            assert a[1] in ("Flat", "Curved")
            self.pieces[int(a[0])]["shape"] = a[1]
            return None
        if fn == "SetPatternHide3D":
            self.pieces[int(a[0])]["hidden"] = bool(a[1])
            return None
        if fn in ("SetPatternPieceElastic", "SetPatternPieceElasticStrengthRatio"):
            self.elastic.append((fn, *a))
            return None
        if fn == "GetAvatarMeasurements":
            return ["CloApiAvatarMeasurement(measurementName='CIRCUMFERENCE_Waist', "
                    "measurementType='Default', value=700.5, basicLength=1)",
                    "CloApiAvatarMeasurement(measurementName='HEIGHT_Total', "
                    "measurementType='Default', value=1755, basicLength=1)"]
        if fn == "Simulate":
            self.simulated += int(a[0])
            return None
        if fn == "SetCamViewPoint":
            self.cam = a[0]
            return None
        if fn == "SetZoomView":
            return None
        if fn == "GetCLOAssetFolderPath":
            return ""
        if fn == "ExportZPrjW":
            os.makedirs(os.path.dirname(a[0]), exist_ok=True)
            open(a[0], "wb").write(b"x")
            self.saved.append(a[0])
            return a[0]
        if fn == "ImportFileW":
            return True
        raise AssertionError(f"fake has no {fn}")


@pytest.fixture
def make(tmp_path, monkeypatch):
    import clo_mcp.operations as ops
    monkeypatch.setattr(ops, "CHECKPOINT_DIR", str(tmp_path / "cp"))

    def _make(**kw):
        return Session(client=FakeBody(**kw))
    return _make


# ---- recipes ---------------------------------------------------------------

EVERYTHING = [
    ("thong", "very low"), ("brief", "low rise bikini"), ("brief", "high waisted full"),
    ("skirt", "mini a-line"), ("skirt", "maxi flared"), ("pencil skirt", None),
    ("skirt", "micro low rise"), ("tank", None), ("crop top", "spaghetti"),
    ("cami", "deep"), ("tee", None), ("tee", "oversized long sleeve"),
    ("top", "boxy cropped short sleeve"), ("dress", "midi a-line"),
    ("dress", "mini bodycon"), ("slip dress", "maxi"),
    ("dress", "knee long sleeve"), ("shorts", None), ("shorts", "micro low rise"),
    ("trousers", "wide leg low rise"), ("jeans", "baggy"), ("leggings", None),
    ("trousers", "barrel cropped high waisted"),
    ("jeans", "baggy low rise barrel slight s twist"),
]


@pytest.mark.parametrize("kind,style", EVERYTHING)
def test_every_recipe_drafts_something_that_will_sew(kind, style):
    garment, unknown = draft(kind, Body(), style=style)
    assert garment.validate() == []
    assert unknown == []
    for piece in garment.pieces:
        assert piece.width > 30 and piece.height > 30


@pytest.mark.parametrize("kind,style", EVERYTHING)
def test_edges_and_clo_lines_stay_in_step(kind, style):
    garment, _ = draft(kind, Body(), style=style)
    for piece in garment.pieces:
        corners = [p for p in piece.clo_points() if p[2] == 0]
        assert len(corners) == len(piece.edges)


def test_recipes_follow_the_body_not_a_table():
    small, _ = draft("skirt", Body(), style="mini")
    big, _ = draft("skirt", Body(waist=800, high_hip=1000, low_hip=1150), style="mini")
    assert big.piece("front").edge_length("waist") > small.piece("front").edge_length("waist") + 50


def test_very_low_matches_the_cut_that_held_on_the_real_avatar():
    # 85 mm front, 235 mm back and a 740 mm band stayed up on FV2.1 Mia;
    # 100 / 200 / 800 slid off.
    g, _ = draft("thong", Body(), style="very low")
    front, back = g.piece("front"), g.piece("back")
    assert front.height == pytest.approx(85, abs=3)
    assert back.height == pytest.approx(235, abs=5)
    band = front.edge_length("waist") + back.edge_length("waist")
    assert band == pytest.approx(740, abs=15)
    assert back.height > front.height + 100


def test_a_front_too_short_to_drape_is_held_and_says_so():
    g, _ = draft("thong", Body(), options={"front_drop_mm": 300})
    assert g.piece("front").height == pytest.approx(80)
    assert any("80 mm" in n for n in g.notes)


def test_style_words_become_options_and_strangers_are_reported():
    opts, unknown = resolve_style("skirt", "maxi, flared and sparkly")
    assert opts == {"length": "maxi", "shape": "flared"}
    assert unknown == ["sparkly"]


def test_longer_phrases_win_over_the_words_inside_them():
    opts, _ = resolve_style("trousers", "wide leg")
    assert opts == {"leg": "wide"}


def test_every_alias_points_at_a_real_recipe():
    for name, (base, _opts) in ALIASES.items():
        assert base in RECIPES, name


def test_an_unknown_garment_names_what_exists():
    with pytest.raises(ValueError) as err:
        draft("kimono", Body())
    assert "clo_build_garment" in str(err.value)


def test_a_clockwise_piece_is_refused_with_the_reason():
    square = [Edge("a", (0, 0)), Edge("b", (0, 100)), Edge("c", (100, 100)),
              Edge("d", (100, 0))]
    g = Garment("x", [Piece("p", square, Placement("Body_Front_Center_5", 50, 1000))], [])
    assert any("clockwise" in p for p in g.validate())


def test_a_seam_that_will_not_close_is_refused():
    def sq(name, w):
        return Piece(name, [Edge("hem", (0, 0)), Edge("r", (w, 0)),
                            Edge("top", (w, 100)), Edge("l", (0, 100))],
                     Placement("Body_Front_Center_5", 50, 1000))
    g = Garment("x", [sq("a", 100), sq("b", 160)],
                [Seam(("a", "hem"), ("b", "hem"))])
    assert any("off by" in p for p in g.validate())


def test_body_is_read_from_clos_measurement_reprs():
    body = Body.from_clo([
        "CloApiAvatarMeasurement(measurementName='CIRCUMFERENCE_LowHip', "
        "measurementType='Default', value=1001.5, basicLength=1001.5)",
        "CloApiAvatarMeasurement(measurementName='SCALE_Hip_Dips', value=50)",
    ])
    assert body.low_hip == 1001.5
    assert body.waist == Body().waist
    assert "1 measurements" in body.source


def test_a_spec_in_plain_data_round_trips():
    g = garment_from_dict({
        "kind": "tube", "worn_above_h": 1000,
        "pieces": [
            {"name": n, "edges": [
                {"name": "hem", "start": [-150, 0]},
                {"name": "side_r", "start": [150, 0], "curve": [[160, 100]]},
                {"name": "top", "start": [150, 200]},
                {"name": "side_l", "start": [-150, 200], "curve": [[-160, 100]]}],
             "place": {"around": a, "top_h": 1300}}
            for n, a in (("front", 50), ("back", 0))],
        "seams": [{"a": "front.side_r", "b": "back.side_l"},
                  {"a": "front.side_l", "b": "back.side_r"}],
    })
    assert g.validate() == []
    assert g.piece("front").placement.around == 50


# ---- building ---------------------------------------------------------------

def test_a_brief_is_created_sewn_placed_and_proved_worn(make):
    s = make()
    out = s.draft_garment("thong", style="very low")
    c = s.client
    assert out["created"] and out["on_body"] is True
    assert [p["name"] for p in c.pieces] == ["front", "back"]
    assert len(c.seams) == 3
    # Same winding everywhere, so every seam is sewn forward against backward.
    assert all((da, db) == (True, False) for *_, da, db in c.seams)
    assert c.simulated == 120
    assert c.cam == 2
    assert out["body"].startswith("avatar")


def test_pieces_are_placed_by_the_height_of_their_top_edge(make):
    s = make()
    s.draft_garment("skirt", style="mini")
    front = s.client.pieces[0]
    height = max(q[1] for q in front["points"]) - min(q[1] for q in front["points"])
    centre = 841.0 + HEEL + 5.8 * front["pos"][1]
    top_barefoot = centre + height / 2.0 - HEEL
    # Asked for: natural waist less the 20 mm drop, plus 10 mm.
    assert top_barefoot == pytest.approx(Body().waist_h - 20 + 10, abs=6)
    assert front["pos"][0] == 50 and s.client.pieces[1]["pos"][0] == 0


def test_the_probe_piece_is_not_left_behind(make):
    s = make()
    s.draft_garment("skirt")
    assert len(s.client.pieces) == 2


def test_a_refused_shape_unwinds_the_whole_build(make):
    s = make(refuse=3)              # the probe is 1, front is 2, back is 3
    out = s.draft_garment("thong")
    assert out["created"] is False
    assert "refused" in out["problems"][0]
    assert s.client.pieces == [] and s.client.seams == []


def test_a_garment_that_slides_off_is_reported_as_a_failure(make):
    s = make(falls=True)
    out = s.draft_garment("thong")
    assert out["created"] and out["on_body"] is False
    assert "slid off" in out["advice"]


def test_no_avatar_means_nothing_is_created(make):
    s = make(avatar=False)
    out = s.draft_garment("skirt")
    assert out["created"] is False and "clo_load_avatar" in out["advice"]
    assert s.client.pieces == []


def test_drafting_replaces_the_scene_but_checkpoints_it_first(make):
    s = make()
    s.draft_garment("skirt")
    out = s.draft_garment("thong")
    assert len(s.client.pieces) == 2
    assert out["checkpoint"] and os.path.exists(out["checkpoint"])
    assert os.path.exists(out["checkpoint"] + ".json")


def test_replace_false_adds_alongside(make):
    s = make()
    s.draft_garment("skirt")
    out = s.draft_garment("tank", replace=False)
    assert len(s.client.pieces) == 4
    assert out["piece_indices"] == {"front": 2, "back": 3}
    assert not any(p["hidden"] for p in s.client.pieces)
    # Seams address the new pieces, not the skirt's.
    assert all(pa >= 2 and pb >= 2 for pa, _, pb, *_ in s.client.seams[2:])


def test_pockets_are_left_off_when_the_rise_cannot_hold_them(make):
    out = make().draft_garment("jeans", options={"drop_mm": 200})
    assert out["patches"] == []
    assert any("pockets left off" in n for n in out["notes"])


def test_a_tee_sews_each_half_cap_to_its_own_armhole(make):
    s = make()
    out = s.draft_garment("tee")
    assert out["created"] and len(s.client.pieces) == 4
    assert len(out["sewn"]) == 10 and "unsewn" not in out


def test_trousers_make_four_panels_on_the_leg_cylinders(make):
    s = make()
    out = s.draft_garment("trousers", style="wide leg")
    assert out["created"] and "unsewn" not in out
    panels = [p for p in s.client.pieces if p["name"] != "waistband"]
    assert {p["arr"] for p in panels} == {
        "Leg_Front_L", "Leg_Front_R", "Leg_Back_L", "Leg_Back_R"}
    # Curved onto a leg, the centre of each panel starts inside the body and
    # the front seam never closes. Flat, it does.
    assert all(p.get("shape") == "Flat" for p in panels)


def test_the_waistband_is_sewn_to_each_panel_in_turn_and_centred_on_the_back(make):
    s = make()
    out = s.draft_garment("trousers")
    c = s.client
    band = out["piece_indices"]["waistband"]
    spans = [(s0, s1) for pa, _la, s0, s1, _pb, _lb in c.partial if pa == band]
    assert spans == [(0.0, 0.25), (0.25, 0.5), (0.5, 0.75), (0.75, 1.0)]
    # Left front, left back, right back, right front: ends meet at the front.
    order = [pb for *_, pb, _lb in c.partial]
    names = {v: k for k, v in out["piece_indices"].items()}
    assert [names[i] for i in order] == ["front_l", "back_l", "back_r", "front_r"]
    # Centred on the front instead, the whole garment twisted round the body.
    assert c.pieces[band]["pos"][0] == 0
    assert out["elastic_applied"] == []


def test_no_waistband_falls_back_to_an_elastic_waist(make):
    s = make()
    out = s.draft_garment("shorts", style="elastic waist")
    assert "waistband" not in out["piece_indices"]
    assert len(out["elastic_applied"]) == 4


def test_jeans_get_back_pockets_sewn_on_three_sides(make):
    s = make()
    out = s.draft_garment("jeans")
    c = s.client
    assert [p["name"] for p in out["patches"]] == ["pocket_r", "pocket_l"]
    assert all(p["made"] and p["sewn"] == [True, True, True] for p in out["patches"])
    # Bottom and both sides, each to the same-numbered internal line, both
    # running the same way.
    assert len(c.patch_seams) == 6
    assert all(seam[1] == seam[4] and seam[5:] == (True, True) for seam in c.patch_seams)
    pocket = c.pieces[out["piece_indices"]["pocket_r"]]
    assert pocket["layer"] == 1 and pocket["shape"] == "Flat"
    # The internal rectangle is drawn where the host panel actually is.
    host = out["piece_indices"]["back_r"]
    xs = [q[0] for q in c.pieces[host]["points"]]
    rect = c.inner[host][0]
    assert min(xs) < rect[0][0] and rect[1][0] < max(xs)


def test_elastic_goes_on_the_named_edges(make):
    s = make()
    out = s.draft_garment("skirt")
    assert out["elastic_applied"] == ["front.waist", "back.waist"]
    waist_line = draft("skirt", Body())[0].piece("front").edge_index("waist")
    assert ("SetPatternPieceElastic", 0, waist_line, True) in s.client.elastic


def test_dry_run_creates_nothing(make):
    s = make()
    out = s.draft_garment("dress", style="midi", create=False)
    assert out["created"] is False and s.client.pieces == []
    assert out["pieces"]["front"]["height_mm"] > 900


def test_unknown_words_come_back_with_the_ones_that_work(make):
    out = make().draft_garment("skirt", style="mini sparkly")
    assert out["words_not_understood"] == ["sparkly"]
    assert "maxi" in out["vocabulary"]


# ---- tweaking ---------------------------------------------------------------

def test_redraft_changes_one_thing_and_keeps_the_rest(make):
    s = make()
    s.draft_garment("skirt", style="mini pencil")
    out = s.redraft(style="maxi")
    assert out["created"]
    assert out["changed"] == {"length": "maxi"}
    assert out["options"]["shape"] == "pencil"
    assert out["pieces"]["front"]["height_mm"] > 900


def test_redraft_by_number(make):
    s = make()
    s.draft_garment("thong", style="low rise")
    out = s.redraft(options={"front_drop_mm": 180})
    assert out["changed"] == {"front_drop_mm": 180}


def test_redraft_with_nothing_drafted_says_so(make):
    with pytest.raises(ValueError):
        make().redraft(style="maxi")


def test_redraft_with_no_change_does_not_rebuild(make):
    s = make()
    s.draft_garment("skirt", style="mini")
    made = s.client.created
    out = s.redraft(style="mini")
    assert out["created"] is False and s.client.created == made


def test_history_records_drafts_and_undo_steps_back(make):
    s = make()
    s.draft_garment("skirt")
    s.draft_garment("thong")
    entries = history()["entries"]
    assert [e["kind"] for e in entries] == ["skirt", "brief"]
    out = s.undo()
    assert out["undone"] == "brief drafted" and "restored" in out
    assert [e["kind"] for e in journal_read()] == ["skirt"]


def test_undoing_the_first_draft_clears_it(make):
    s = make()
    s.draft_garment("skirt")
    out = s.undo()
    assert out["how"] == "pieces removed" and s.client.pieces == []


def test_vocabulary_lists_every_garment():
    v = vocabulary()
    assert set(v["garments"]) == set(RECIPES)
    assert vocabulary("thong")["kind"] == "brief"


# ---- restore is checked -------------------------------------------------------

def test_restore_reports_what_came_back_against_what_was_saved(make):
    s = make()
    s.draft_garment("skirt")
    saved = s.save_checkpoint("x")
    assert saved["pieces"] == 2
    ok = s.restore(saved["path"])
    assert ok["check"]["verified"] is True
    # The file "restores" a scene with a piece missing.
    del s.client.pieces[1]
    bad = s.restore(saved["path"])
    assert bad["check"]["verified"] is False
    assert "2 pieces were saved, 1 came back" in bad["check"]["differences"][0]


def test_restore_without_a_record_lists_instead_of_vouching(make):
    s = make()
    s.draft_garment("skirt")
    out = s.restore("C:/somewhere/else.zprj")
    assert out["check"]["verified"] is None and len(out["check"]["contents"]) == 2


def test_a_twist_turns_the_hem_and_leaves_the_seat_alone():
    plain, _ = draft("jeans", Body(), style="barrel")
    turned, _ = draft("jeans", Body(), style="barrel s twist")
    assert turned.options["twist_mm"] == 20
    assert turned.validate() == []
    a, b = plain.piece("front_l"), turned.piece("front_l")
    # Same width, same waist and crotch; only the leg below has turned.
    assert b.edge_length("hem") == pytest.approx(a.edge_length("hem"))
    assert b.edge_length("waist") == pytest.approx(a.edge_length("waist"))
    assert b.edge_length("centre") == pytest.approx(a.edge_length("centre"))
    assert b.edges[0].start[0] == pytest.approx(a.edges[0].start[0] - 20)
    back_a, back_b = plain.piece("back_r"), turned.piece("back_r")
    assert back_b.edges[0].start[0] == pytest.approx(back_a.edges[0].start[0] + 20)


def test_his_first_request_reads_the_way_he_meant_it():
    opts, unknown = resolve_style(
        "trousers", "baggy lowrise with slight barrel S twist")
    assert unknown == []
    assert opts["leg"] == "slight barrel" and opts["ease_mm"] == 140
    assert opts["drop_mm"] == 100 and opts["twist_mm"] == 20
    # On its own, baggy still means a baggy leg.
    assert resolve_style("trousers", "baggy")[0]["leg"] == "baggy"
