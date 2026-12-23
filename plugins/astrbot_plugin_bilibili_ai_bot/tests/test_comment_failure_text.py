"""未知返回码的失败文案只回码，不回显上游 message（qq-bridge-plus 机制：绝不转发上游原文）。"""


def test_comment_failure_text_hides_upstream_message():
    from core.tools.actions import comment_failure_text

    text = comment_failure_text("code:-400 请求错误 request_id=abc123")
    assert "-400" in text
    assert "request_id" not in text
    assert "请求错误" not in text


def test_comment_failure_text_keeps_known_reasons():
    from core.tools.actions import COMMENT_FAILURES, comment_failure_text

    for reason, expected in COMMENT_FAILURES.items():
        assert comment_failure_text(reason) == expected


def test_comment_failure_text_without_code():
    from core.tools.actions import comment_failure_text

    text = comment_failure_text("error")
    assert "B站返回" not in text
