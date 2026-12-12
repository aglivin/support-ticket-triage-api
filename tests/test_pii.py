"""PII masking: unit tests for app/services/pii.py."""

import pytest

from app.services.pii import mask_for_llm

# ── Email masking ─────────────────────────────────────────────────────────────


def test_email_local_part_is_masked():
    result = mask_for_llm("Contact me at maria@example.com please")
    assert "maria" not in result
    assert "[EMAIL_1]@example.com" in result


def test_email_domain_is_preserved():
    result = mask_for_llm("From enterprise@bigcorp.io")
    assert "bigcorp.io" in result


def test_multiple_emails_get_sequential_tokens():
    result = mask_for_llm("Send to a@x.com and b@y.com")
    assert "[EMAIL_1]@x.com" in result
    assert "[EMAIL_2]@y.com" in result


# ── API key masking ───────────────────────────────────────────────────────────


def test_anthropic_key_is_redacted():
    text = "My key is sk-ant-api03-AAAAAAAAAAAAAAAA and it stopped working"
    result = mask_for_llm(text)
    assert "sk-ant-api03" not in result
    assert "[REDACTED_KEY]" in result


def test_openai_style_key_is_redacted():
    text = "Here is my key: sk-aBcDeFgHiJkLmNoPqRsTuVwXyZ123456"
    result = mask_for_llm(text)
    assert "sk-" not in result
    assert "[REDACTED_KEY]" in result


def test_aws_access_key_is_redacted():
    text = "AWS key: AKIAIOSFODNN7EXAMPLE used in prod"
    result = mask_for_llm(text)
    assert "AKIAIOSFODNN7EXAMPLE" not in result
    assert "[REDACTED_KEY]" in result


# ── Phone masking ─────────────────────────────────────────────────────────────


def test_us_phone_is_masked():
    result = mask_for_llm("Call me at 555-867-5309 anytime")
    assert "555-867-5309" not in result
    assert "[PHONE_1]" in result


def test_international_phone_is_masked():
    result = mask_for_llm("Reach me at +44 7911 123456")
    assert "+44 7911 123456" not in result
    assert "[PHONE_1]" in result


# ── IBAN masking ──────────────────────────────────────────────────────────────


def test_iban_is_redacted():
    result = mask_for_llm("Please refund to GB29NWBK60161331926819")
    assert "GB29NWBK60161331926819" not in result
    assert "[REDACTED_IBAN]" in result


def test_iban_with_spaces_is_fully_redacted():
    result = mask_for_llm("Refund to AT61 1904 3002 3457 3201 please")
    assert result == "Refund to [REDACTED_IBAN] please"


@pytest.mark.parametrize("prefix", ["ghp", "gho", "ghu", "ghs", "ghr"])
def test_github_token_is_redacted(prefix):
    token = prefix + "_" + "aB3dE6gH9jK2mN5pQ8sT1vW4yZ7bC0eF3hJ6"
    result = mask_for_llm(f"My token {token} leaked")
    assert result == "My token [REDACTED_KEY] leaked"


def test_github_fine_grained_token_is_redacted():
    token = (
        "github_pat_11ABCDEFG0aB3dE6gH9jK2_mN5pQ8sT1vW4yZ7bC0eF3hJ6kL9nP2rS5uV8xA1cD4fG7iJ0lM3oQ6"
    )
    result = mask_for_llm(f"Token: {token}")
    assert result == "Token: [REDACTED_KEY]"


@pytest.mark.parametrize("phone", ["0664 1234567", "0664 123 4567", "06641234567", "0316/1234567"])
def test_local_phone_with_leading_zero_is_fully_masked(phone):
    result = mask_for_llm(f"Call {phone} today")
    assert result == "Call [PHONE_1] today"


# ── Clean text is unchanged ───────────────────────────────────────────────────


def test_plain_text_is_unchanged():
    text = "The app crashes when I export to PDF on macOS 14."
    assert mask_for_llm(text) == text
