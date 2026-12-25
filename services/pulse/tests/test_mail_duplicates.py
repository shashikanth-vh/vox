"""Release 388: one conversation is one interaction, whoever's mailbox it is read from.

Two gaps closed: a colleague copied in LATER holds the thread from a later message (its
References header still names the first), and two people's copies hold different
messages — which used to read as "the conversation grew" on every pass."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.mail import reader as mailr
from app.mail.store import MailStore
from tests.test_mailbox import ACME, D0, INTERNAL, LABELS, FakeGoogle, FakeRegister, _connected, _msg, _thread

A, B = "prateek@evamfinance.com", "kannan@evamfinance.com"
ROOT = "<m1@acmesolar.in>"


def _m(n: int, sender: str, to: str, text: str, **kw):
    refs = {} if n == 1 else {"References": " ".join(f"<m{i}@acmesolar.in>" for i in range(1, n)),
                              "In-Reply-To": f"<m{n - 1}@acmesolar.in>"}
    return _msg(f"x{n}-{sender[:2]}", sender, to, D0 + timedelta(hours=n), "Re: Term loan for Jodhpur",
                text, rfc=f"<m{n}@acmesolar.in>", extra_headers=refs, **kw)


M1 = lambda: _m(1, "Ravi Shah <ravi@acmesolar.in>", A,  # noqa: E731
                "We need a term loan of Rs 25 crore for the Jodhpur plant.")
M2 = lambda: _m(2, f"Prateek <{A}>", "ravi@acmesolar.in",  # noqa: E731
                "Sure, please share audited financials for three years.")
M3 = lambda cc="": _m(3, "Ravi Shah <ravi@acmesolar.in>", A,  # noqa: E731
                      "Attached are the financials; the sanction timeline?", cc=cc)
M4 = lambda: _m(4, f"Kannan <{B}>", "ravi@acmesolar.in",  # noqa: E731
                "Kannan here, taking this forward; site visit next week.")


def _reader(tmp_path):
    google = FakeGoogle(A, {})
    reg = FakeRegister([ACME])
    store = MailStore(str(tmp_path / "mail.json"))
    cfg = mailr.MailConfig(internal_domains=INTERNAL, excluded_labels=LABELS)
    r = mailr.MailReader(store, google, mailr.Extractor("stub"), reg.firms_fn, reg.subject_fn,
                         reg.file_fn, reg.intel_fn, cfg, ["EVAM"])
    _connected(r, A)
    _connected(r, B)
    return r, google, reg


async def _pass(r, google, who, threads):
    google.threads = threads
    google.added = list(threads)
    return await r.run_mailbox("EVAM", who)


@pytest.mark.asyncio
async def test_a_colleague_copied_in_later_does_not_file_the_conversation_again(tmp_path):
    r, google, reg = _reader(tmp_path)
    await _pass(r, google, A, {"ta": _thread("ta", M1(), M2(), M3(cc=B))})
    assert len(reg.filed) == 1
    # Kannan was copied in on message 3: his Gmail thread starts there
    stats = await _pass(r, google, B, {"tb": _thread("tb", M3(cc=B))})
    assert stats["filed"] == 0 and len(reg.filed) == 1, "same conversation, read from another mailbox"
    rec = next(iter(r.store.tenant("EVAM")["conversations"].values()))
    assert len(r.store.tenant("EVAM")["conversations"]) == 1 and rec["entity_id"] == "e-acme"


@pytest.mark.asyncio
async def test_copies_holding_different_messages_do_not_refile_on_every_pass(tmp_path):
    r, google, reg = _reader(tmp_path)
    a_copy = {"ta": _thread("ta", M1(), M2(), M3(cc=B))}
    await _pass(r, google, A, a_copy)
    # Kannan's copy: the start, plus his own reply that Prateek was not on
    b_copy = {"tb": _thread("tb", M1(), M3(cc=B), M4())}
    await _pass(r, google, B, b_copy)
    assert len(reg.filed) == 2, "Kannan's reply is new: the conversation grew once"
    for _ in range(2):                         # passes alternate: nothing new in either copy
        await _pass(r, google, A, a_copy)
        await _pass(r, google, B, b_copy)
    assert len(reg.filed) == 2
    rec = next(iter(r.store.tenant("EVAM")["conversations"].values()))
    assert sorted(rec["mailboxes"]) == [B, A] or sorted(rec["mailboxes"]) == sorted([A, B])
    assert len(rec["interaction_ids"]) == len(set(rec["interaction_ids"])) == 2


@pytest.mark.asyncio
async def test_conversations_filed_before_this_release_are_found_again(tmp_path):
    """Filed under the old identity (a later copy's own first message), with no message
    list: the same copy read again files nothing; a newer message files once."""
    r, google, reg = _reader(tmp_path)
    copy = {"tb": _thread("tb", M3(cc=B))}
    await _pass(r, google, B, copy)
    assert len(reg.filed) == 1
    convs = r.store.tenant("EVAM")["conversations"]
    (k, rec), = convs.items()
    # as a pre-388 store held it: under this copy's own first message, no "rfcs"
    from app.mail.threads import parse_thread
    legacy = parse_thread(copy["tb"]).legacy_key
    convs.clear()
    rec.pop("rfcs", None)
    convs[legacy] = rec
    assert legacy != k
    await _pass(r, google, B, copy)
    assert len(reg.filed) == 1 and set(convs) == {legacy}
    await _pass(r, google, B, {"tb": _thread("tb", M3(cc=B), M4())})
    assert len(reg.filed) == 2 and set(convs) == {legacy}


def test_the_conversation_identity_is_its_first_message_in_every_copy():
    from app.mail.threads import parse_thread
    full = parse_thread(_thread("ta", M1(), M2(), M3()))
    late = parse_thread(_thread("tb", M3()))
    assert full.key == late.key and full.key == full.legacy_key and late.legacy_key != late.key
