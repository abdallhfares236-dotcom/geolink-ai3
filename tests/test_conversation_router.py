from conversation_router import classify_request, parse_chat_command


def test_ordinary_message_uses_unified_agent_lane():
    decision = classify_request("اشرح لي كيف يعمل التخطيط المستمر")
    assert decision.lane == "agent"


def test_explicit_team_request_uses_team_lane():
    decision = classify_request("نفذ هذا الهدف عبر فريق الوكلاء")
    assert decision.lane == "team"


def test_explicit_background_request_uses_background_lane():
    decision = classify_request("تابع هذه المهمة في الخلفية بعد إغلاق المحادثة")
    assert decision.lane == "background"


def test_status_command_is_routed_without_model_call():
    assert parse_chat_command("/status") == ("status", "")
    assert classify_request("/status").lane == "command"


def test_long_job_command_preserves_payload():
    assert parse_chat_command("/long بناء النظام || تصميم || اختبار") == (
        "long", "بناء النظام || تصميم || اختبار"
    )


def test_unknown_slash_command_is_not_silently_treated_as_agent_prompt():
    assert classify_request("/delete-all") == type(classify_request("/status"))(
        "command", "unknown"
    )


def test_sandbox_and_handoff_are_chat_commands():
    assert parse_chat_command("/sandbox") == ("sandbox", "")
    assert parse_chat_command("/handoff") == ("handoff", "")


def test_skill_workflow_commands_keep_payload():
    assert parse_chat_command("/propose-skill safe_ratio || check_ratio || ratio tool || def check_ratio(a, b): return a / b") == (
        "propose-skill", "safe_ratio || check_ratio || ratio tool || def check_ratio(a, b): return a / b"
    )
    assert parse_chat_command("/promote-skill safe_ratio") == ("promote-skill", "safe_ratio")


def test_provider_status_is_a_local_chat_command():
    assert parse_chat_command('/providers') == ('providers', '')
    assert classify_request('/providers').lane == 'command'


def test_explanatory_team_question_stays_in_conversation_lane():
    assert classify_request("ما هو فريق الوكلاء وكيف يعمل؟").lane == "agent"


def test_background_phrase_without_execution_intent_stays_in_conversation_lane():
    assert classify_request("اشرح لي معنى المهام التي تعمل في الخلفية").lane == "agent"


def test_tool_approval_commands_are_routed_only_as_explicit_commands():
    assert parse_chat_command("/approvals") == ("approvals", "")
    assert parse_chat_command("/approve-tool 123e4567-e89b-12d3-a456-426614174000") == (
        "approve-tool", "123e4567-e89b-12d3-a456-426614174000"
    )
    assert parse_chat_command("/reject-tool request-7") == ("reject-tool", "request-7")
    assert classify_request("/approve-tool request-7").lane == "command"
