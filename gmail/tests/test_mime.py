"""Gmail MIME extraction: bodies, charsets, URL stripping, attachment metadata and invalid input. Not covered, on
purpose: unknown-charset fallback, optional Bcc, the body cap."""
import base64
from collections import Counter
from email import policy
from email.message import EmailMessage
import hashlib
import json
import quopri
import unittest
from unittest import mock
from gmail.mime import extract
from appkit.archive import FetchError
from .fixtures import raw_message
from tests.core import appfix as h


def wrap(data):
    return dict(raw_message(), raw=data)


class MimeTests(unittest.TestCase):
    CASES = 200

    def test_bodies_charsets_and_urls(self):
        html = EmailMessage()
        html.set_content("<style>secret</style><script>secret</script><p>one</p><div>two &amp; three</div>", subtype="html")
        urls = EmailMessage()
        urls["Subject"] = "HTTPS://example.org/reset?token=synthetic#frag"
        urls.set_content("HTTPS://example.org/reset?token=synthetic#frag Http://example.net/path?q=synthetic#frag")
        urls.add_attachment(b"x", maintype="application", subtype="octet-stream", filename="Http://example.net/f?q=s#frag")
        cases = [(raw_message(body="plain synthetic", html="<p>html synthetic</p>")["raw"], "plain synthetic"),
                 (html.as_bytes(), "one\ntwo & three"),
                 (urls.as_bytes(), "https://example.org/reset http://example.net/path")]
        for charset in ("utf-8", "cp949"):
            for cte in ("base64", "quoted-printable"):
                msg = EmailMessage(policy=policy.default)
                msg.set_content("합성 배포", charset=charset, cte=cte)
                cases.append((msg.as_bytes(), "합성 배포"))
        for raw, body in cases:
            with self.subTest(body=body):
                self.assertEqual(extract(wrap(raw))["body_text"], body)
        value = extract(wrap(urls.as_bytes()))      # URL query and fragment are dropped from headers and file names too
        self.assertEqual((value["subject"], value["attachments"][0]["filename"]),
                         ("https://example.org/reset", "http://example.net/f"))

    def test_attachment_metadata_and_invalid_input(self):
        payload = b"synthetic attachment"
        obj = extract(raw_message(html="<p>synthetic</p>", attachment=payload))
        self.assertEqual(obj["attachments"], [{"part_path": "2", "filename": "synthetic.bin",
                                               "mime_type": "application/octet-stream", "size": len(payload),
                                               "sha256": hashlib.sha256(payload).hexdigest()}])
        self.assertNotIn("synthetic attachment", obj["body_text"])
        msg = EmailMessage()                         # a binary leaf without a disposition: metadata only
        msg.set_content("synthetic body")
        msg.make_mixed()
        leaf = EmailMessage()
        leaf.set_content(b"synthetic binary bytes", maintype="application", subtype="octet-stream", cte="base64")
        msg.attach(leaf)
        value = extract(wrap(msg.as_bytes()))
        self.assertEqual(([a["part_path"] for a in value["attachments"]], "synthetic binary" in json.dumps(value)),
                         (["2"], False))
        for field, bad in (("raw", "text"), ("id", "BAD"), ("threadId", "word"), ("internalDate", -1),
                           ("internalDate", 2 ** 63 - 1), ("internalDate", "0")):
            with self.subTest(field=field), self.assertRaises(FetchError):
                extract(dict(raw_message(), **{field: bad}))

    def test_a_header_that_pythons_parser_fails_on_costs_no_message(self):
        """Its text is kept as it was sent, and the rest of the message as ever."""
        for head, field, text in ((b"Cc: (=@): ", "cc", "(=@):"), (b"To: (=@):\r\n \xea\xb0\x80", "to", "(=@): 가"),
                                  (b"Bcc: (;,)=?utf-8?q?=0D", "bcc", "(;,)=?utf-8?q?=0D"),
                                  (b'Content-Type: text/plain; charset="a\x00b"', "subject", "synthetic")):
            with self.subTest(head=head):
                value = extract(wrap(b"Subject: synthetic\r\n" + head + b"\r\n\r\nbody"))
                self.assertEqual((value[field], value["subject"], value["body_text"]), (text, "synthetic", "body"))
        for raw in ("Content-Type: text/plain; 가*\r\n\r\nx".encode(),
                    b"Content-Type: message/rfc822\r\n\r\n" * 1500 + b"x"):
            with self.subTest(raw[:40]), self.assertRaises(FetchError):
                extract(raw_message("aaaa") | {"raw": raw})
        with mock.patch.object(EmailMessage, "iter_parts", side_effect=IndexError), self.assertRaises(FetchError):
            extract(raw_message(html="<p>synthetic</p>"))       # one it cannot take apart is refused, not raised

    def test_random_messages_never_raise_and_carry_no_nul(self):
        """For all messages of nested multiparts, charsets that lie about their bytes, base64 (broken too),
        quoted-printable and empty parts, NULs and control characters included: extract never raises and no text it
        returns holds a NUL (invariant)."""
        seen = Counter()
        charsets = ("utf-8", "cp949", "euc-kr", "latin-1", "utf-16", "ascii", "x-unknown", "")

        def part(rnd, depth):
            if depth < 3 and rnd.random() < 0.4:
                seen["multipart"] += 1
                boundary = f"b{depth}x{rnd.randrange(10 ** 6)}".encode()
                kids = b"".join(b"--" + boundary + b"\r\n" + part(rnd, depth + 1) + b"\r\n"
                                for _ in range(rnd.randint(0, 3)))
                subtype = rnd.choice((b"mixed", b"alternative"))
                return (b'Content-Type: multipart/%s; boundary="%s"\r\n\r\n' % (subtype, boundary) + kids + rnd.choice((b"--" + boundary + b"--\r\n", b"")))
            text = "".join(rnd.choice("a <p>합성\x00\x01\r\n=&amp;http://x.org/?q#f") for _ in range(rnd.randint(0, 30)))
            declared, used = rnd.choice(charsets), rnd.choice(charsets[:6])
            seen["lie"] += declared != used
            data = text.encode(used, "replace")
            cte = rnd.choice(("base64", "broken base64", "quoted-printable", "8bit", ""))
            seen[cte] += 1
            data = {"base64": base64.encodebytes(data), "broken base64": base64.b64encode(data)[:-1] + b"!",
                    "quoted-printable": quopri.encodestring(data)}.get(cte, data)
            head = b"Content-Type: %s; charset=%s\r\n" % (rnd.choice((b"text/plain", b"text/html", b"application/x")),
                                                         declared.encode())
            if rnd.random() < 0.3:
                head += b'Content-Disposition: attachment; filename="f\x00\x01.bin"\r\n'
            return head + (b"Content-Transfer-Encoding: %s\r\n" % cte.split()[-1].encode() if cte else b"") + b"\r\n" + data

        def check(rnd):
            subject = rnd.choice((b"plain\x00", b"=?utf-8?q?a=00b?=", b"=?x-unknown?b?AAAA?=", b""))
            seen["nul"] += b"\x00" in subject
            value = extract(wrap(b"Subject: " + subject + b"\r\n" + part(rnd, 0)))
            texts = [*value.values(), *(v for a in value["attachments"] for v in a.values())]
            self.assertFalse([t for t in texts if isinstance(t, str) and "\x00" in t])
        h.forall(check, self.CASES)
        self.assertTrue(min(seen.values()) >= 20, seen)
