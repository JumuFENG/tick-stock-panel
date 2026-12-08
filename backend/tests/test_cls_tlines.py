from app.services.cls_tlines import fetch_tlines, from_secu_code, to_secu_code, _minute_to_hhmm


def test_secu_code_roundtrip():
    assert to_secu_code("600519.SH") == "sh600519"
    assert to_secu_code("000001.SZ") == "sz000001"
    assert to_secu_code("430047.BJ") == "430047.BJ"
    assert from_secu_code("sh600519") == "600519.SH"
    assert from_secu_code("430047.BJ") == "430047.BJ"
    assert to_secu_code("bad") is None


def test_minute_to_hhmm():
    assert _minute_to_hhmm(931) == "09:31"
    assert _minute_to_hhmm(1305) == "13:05"
    assert _minute_to_hhmm("09:31") == "09:31"
    assert _minute_to_hhmm(2500) is None


def test_fetch_tlines_normalizes(monkeypatch):
    class Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "data": {
                    "sh600519": {
                        "line": [
                            {"minute": 931, "last_px": 100.0, "change": 0.01, "av_px": 99.5},
                            {"minute": 932, "last_px": 101.0, "change": 0.02},
                        ]
                    }
                }
            }

    monkeypatch.setattr("app.services.cls_tlines.httpx.get", lambda *a, **k: Resp())
    out = fetch_tlines(["600519.SH"])
    assert "600519.SH" in out
    pts = out["600519.SH"]
    assert pts[0]["time"] == "09:31"
    assert pts[0]["price"] == 100.0
    assert pts[0]["change"] == 0.01
    assert pts[0]["avg_price"] == 99.5
