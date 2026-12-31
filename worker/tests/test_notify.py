"""Notification content, settings and senders. Standard library only: runs without any installed package."""
import json
import socketserver
import threading
import unittest
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

import notify
import webhook_sink
from notify import DeliveryError, EmailSender, Settings, WebhookSender

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


def incident(**extra):
    return {"_id": "failed-logins-per-ip:300:1796817600:203.0.113.7", "rule": "failed-logins-per-ip", "severity": "medium",
            "source_ip": "203.0.113.7", "window_start": NOW, "window_end": NOW + timedelta(seconds=300),
            "event_ids": ["a", "b", "c", "d", "e"], "simulated": True, **extra}


def settings(**extra):
    base = {"NOTIFY_SMTP_HOST": "smtp.example", "NOTIFY_SMTP_TO": "soc@example.org", "NOTIFY_WEBHOOK_URL": "http://hook.example/x"}
    return Settings.from_env({**base, **extra})


class SettingsTests(unittest.TestCase):
    def test_defaults_have_no_channel(self):
        s = Settings.from_env({})
        self.assertEqual(s.channels(), ())
        self.assertEqual((s.cooldown_s, s.base_url), (900, "http://localhost:8000"))

    def test_channels_follow_what_is_configured(self):
        self.assertEqual(settings().channels(), ("email", "webhook"))
        self.assertEqual(settings(NOTIFY_WEBHOOK_URL="").channels(), ("email",))
        self.assertEqual(settings(NOTIFY_SMTP_HOST="", NOTIFY_SMTP_TO="").channels(), ("webhook",))

    def test_invalid_values_are_refused_with_a_clear_message(self):
        bad = [({"NOTIFY_COOLDOWN_SECONDS": "x"}, "integers"), ({"NOTIFY_COOLDOWN_SECONDS": "-1"}, "between 0"),
               ({"NOTIFY_COOLDOWN_SECONDS": "99999"}, "between 0"), ({"NOTIFY_SMTP_PORT": "0"}, "valid port"),
               ({"NOTIFY_SMTP_TO": ""}, "required"), ({"NOTIFY_SMTP_TO": "no-at-sign"}, "plain addresses"),
               ({"NOTIFY_SMTP_TO": "a@b.c\r\nBcc: x@y.z"}, "plain addresses"), ({"NOTIFY_WEBHOOK_FORMAT": "irc"}, "one of"),
               ({"NOTIFY_WEBHOOK_URL": "file:///etc/passwd"}, "http"), ({"NOTIFY_WEBHOOK_URL": "ftp://h/x"}, "http")]
        for env, expected in bad:
            with self.subTest(env=env), self.assertRaisesRegex(ValueError, expected):
                settings(**env)

    def test_the_public_summary_never_contains_a_secret_or_a_url_path(self):
        s = settings(NOTIFY_SMTP_PASSWORD="hunter2", NOTIFY_WEBHOOK_URL="https://hooks.example/services/T000/B000/SECRETTOKEN")
        text = json.dumps(s.public_summary())
        for secret in ("hunter2", "SECRETTOKEN", "T000"):
            self.assertNotIn(secret, text)
        self.assertEqual(s.public_summary()["webhook"]["target"], "hooks.example")
        self.assertNotIn("hunter2", repr(s))
        self.assertNotIn("SECRETTOKEN", repr(s))


class ContentTests(unittest.TestCase):
    def test_links_point_to_the_incident_and_to_the_matching_search(self):
        links = notify.links("http://soc.local", incident())
        self.assertEqual(links["incident"], "http://soc.local/incidents/failed-logins-per-ip:300:1796817600:203.0.113.7")
        self.assertEqual(links["search"], "http://soc.local/search?ip=203.0.113.7&from=2026-12-09T12%3A00%3A00Z&to=2026-12-09T12%3A05%3A00Z")

    def test_a_single_event_gets_a_few_minutes_around_it(self):
        links = notify.links("http://x", incident(window_end=NOW))
        self.assertIn("from=2026-12-09T11%3A55%3A00Z", links["search"])
        self.assertIn("to=2026-12-09T12%3A05%3A00Z", links["search"])

    def test_the_description_is_in_french_and_names_the_country(self):
        info = notify.describe(incident(rule="login-from-disallowed-country", severity="high", country="RU", event_ids=["x"]))
        self.assertEqual(info["title"], "[Élevée] Connexion depuis un pays non autorisé")
        self.assertIn("IP 203.0.113.7 (RU)", info["summary"])

    def test_email_has_text_and_html_and_both_links(self):
        message = notify.render_email(settings(PUBLIC_BASE_URL="http://soc.local"), incident())
        self.assertIn("203.0.113.7", message["Subject"])
        self.assertEqual(message["To"], "soc@example.org")
        self.assertEqual(message["X-SentinelOps-Severity"], "medium")
        text, page = message.get_body(("plain",)).get_content(), message.get_body(("html",)).get_content()
        for part in (text, page):
            self.assertIn("http://soc.local/incidents/", part)
            self.assertIn("/search?ip=203.0.113.7", part)

    def test_html_escapes_anything_that_came_from_logs(self):
        message = notify.render_email(settings(), incident(source_ip="<script>alert(1)</script>"))
        page = message.get_body(("html",)).get_content()
        self.assertNotIn("<script>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_a_test_email_says_so(self):
        message = notify.render_email(settings(), notify.sample_incident(NOW), test=True)
        self.assertTrue(message["Subject"].startswith("[TEST]"))

    def test_each_webhook_format_has_its_required_shape(self):
        generic = notify.webhook_payload(settings(), incident())
        self.assertEqual((generic["event"], generic["severity"], generic["events"]), ("incident.created", "medium", 5))
        self.assertIn("incident", generic["links"])
        self.assertIn("text", notify.webhook_payload(settings(NOTIFY_WEBHOOK_FORMAT="slack"), incident()))
        self.assertIn("content", notify.webhook_payload(settings(NOTIFY_WEBHOOK_FORMAT="discord"), incident()))
        card = notify.webhook_payload(settings(NOTIFY_WEBHOOK_FORMAT="teams"), incident(severity="critical"))
        self.assertEqual((card["@type"], card["themeColor"]), ("MessageCard", "8b1e3f"))

    def test_a_long_discord_message_is_cut_below_the_platform_limit(self):
        long_ip = "x" * 3000
        self.assertLessEqual(len(notify.webhook_payload(settings(NOTIFY_WEBHOOK_FORMAT="discord"), incident(source_ip=long_ip))["content"]), 1900)


class RetryTests(unittest.TestCase):
    def test_backoff_doubles_and_is_capped(self):
        self.assertEqual([notify.backoff(n).total_seconds() for n in (1, 2, 3, 4)], [30, 60, 120, 240])
        self.assertEqual(notify.backoff(50).total_seconds(), 3600)
        self.assertEqual(notify.backoff(1, base=5).total_seconds(), 5)

    def test_errors_are_scrubbed_before_they_are_stored_or_shown(self):
        s = settings(NOTIFY_SMTP_PASSWORD="hunter2", NOTIFY_WEBHOOK_URL="https://hooks.example/T/SECRET")
        text = notify._scrub("failed https://hooks.example/T/SECRET with hunter2 " + "x" * 500, s)
        self.assertNotIn("SECRET", text)
        self.assertNotIn("hunter2", text)
        self.assertLessEqual(len(text), 200)


class _SMTP(socketserver.StreamRequestHandler):
    def handle(self):
        server = self.server
        send = lambda text: self.wfile.write((text + "\r\n").encode())  # noqa: E731
        send("220 fake ESMTP")
        body, receiving, sender, rcpts = [], False, "", []
        for raw in self.rfile:
            line = raw.decode().rstrip("\r\n")
            if receiving:
                if line == ".":
                    receiving = False
                    server.messages.append({"from": sender, "to": rcpts, "data": "\n".join(body)})
                    send("250 queued")
                    body = []
                else:
                    body.append(line[1:] if line.startswith("..") else line)
                continue
            command = line.upper()
            if command.startswith(("EHLO", "HELO")):
                send("250 fake")
            elif command.startswith("MAIL FROM"):
                sender = line.split(":", 1)[1].strip(" <>")
                send("250 ok")
            elif command.startswith("RCPT TO"):
                address = line.split(":", 1)[1].strip(" <>")
                if address in server.refuse:
                    send("550 no such user")
                else:
                    rcpts.append(address)
                    send("250 ok")
            elif command == "DATA":
                send("354 go")
                receiving = True
            elif command == "QUIT":
                send("221 bye")
                return
            else:
                send("250 ok")


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _SMTP)
        self.messages, self.refuse = [], set()


class SenderTests(unittest.TestCase):
    def serve(self, server):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def test_email_is_delivered_over_smtp(self):
        server = _Server()
        self.serve(server)
        port = server.server_address[1]
        EmailSender(settings(NOTIFY_SMTP_HOST="127.0.0.1", NOTIFY_SMTP_PORT=str(port),
                             NOTIFY_SMTP_TO="a@example.org,b@example.org")).send(incident())
        (sent,) = server.messages
        self.assertEqual(sent["to"], ["a@example.org", "b@example.org"])
        self.assertIn("203.0.113.7", sent["data"])

    def test_an_unreachable_mail_server_is_a_retryable_error(self):
        with self.assertRaises(DeliveryError) as caught:
            EmailSender(settings(NOTIFY_SMTP_HOST="127.0.0.1", NOTIFY_SMTP_PORT="1")).send(incident())
        self.assertTrue(caught.exception.retryable)

    def test_refused_recipients_are_not_retried(self):
        server = _Server()
        server.refuse = {"soc@example.org"}
        self.serve(server)
        with self.assertRaises(DeliveryError) as caught:
            EmailSender(settings(NOTIFY_SMTP_HOST="127.0.0.1", NOTIFY_SMTP_PORT=str(server.server_address[1]))).send(incident())
        self.assertFalse(caught.exception.retryable)

    def test_one_refused_recipient_among_several_is_reported(self):
        server = _Server()
        server.refuse = {"bad@example.org"}
        self.serve(server)
        with self.assertRaises(DeliveryError) as caught:
            EmailSender(settings(NOTIFY_SMTP_HOST="127.0.0.1", NOTIFY_SMTP_PORT=str(server.server_address[1]),
                                 NOTIFY_SMTP_TO="ok@example.org,bad@example.org")).send(incident())
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(len(server.messages), 1)  # the valid recipient still got it


class _Hook(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        length = int(self.headers["Content-Length"])
        self.server.bodies.append(json.loads(self.rfile.read(length)))
        self.server.agents.append(self.headers["User-Agent"])
        self.send_response(self.server.status)
        for name, value in self.server.headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):  # noqa: N802 - a followed redirect arrives as a GET: it must be recorded too
        self.server.gets.append(self.path)
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *_):
        return


class WebhookTests(unittest.TestCase):
    def hook(self, status=200, headers=None):
        server = HTTPServer(("127.0.0.1", 0), _Hook)
        server.bodies, server.agents, server.gets, server.status, server.headers = [], [], [], status, headers or {}
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, f"http://127.0.0.1:{server.server_address[1]}/hook"

    def test_demo_receiver_deduplicates_retries_by_delivery_id(self):
        webhook_sink.RECEIVED.clear()
        webhook_sink.DELIVERY_KEYS.clear()
        self.addCleanup(webhook_sink.RECEIVED.clear)
        self.addCleanup(webhook_sink.DELIVERY_KEYS.clear)
        server = HTTPServer(("127.0.0.1", 0), webhook_sink.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}/hook"
        sender = WebhookSender(settings(NOTIFY_WEBHOOK_URL=url))
        for key in ("first", "first", "second"):
            sender.send(incident(), delivery_id=key)
        self.assertEqual(len(webhook_sink.RECEIVED), 2)

    def test_the_payload_is_posted_as_json(self):
        server, url = self.hook()
        WebhookSender(settings(NOTIFY_WEBHOOK_URL=url)).send(incident())
        self.assertEqual(server.bodies[0]["event"], "incident.created")
        self.assertEqual(server.agents, ["SentinelOps-Notifier/1"])

    def test_server_errors_and_throttling_are_retryable(self):
        for status in (500, 503, 429, 408):
            server, url = self.hook(status)
            with self.subTest(status=status), self.assertRaises(DeliveryError) as caught:
                WebhookSender(settings(NOTIFY_WEBHOOK_URL=url)).send(incident())
            self.assertTrue(caught.exception.retryable)

    def test_client_errors_are_permanent(self):
        for status in (400, 401, 403, 404):
            server, url = self.hook(status)
            with self.subTest(status=status), self.assertRaises(DeliveryError) as caught:
                WebhookSender(settings(NOTIFY_WEBHOOK_URL=url)).send(incident())
            self.assertFalse(caught.exception.retryable)

    def test_redirects_are_not_followed(self):
        for status in (301, 302, 303, 307, 308):
            target, target_url = self.hook()
            server, url = self.hook(status, {"Location": target_url})
            with self.subTest(status=status):
                with self.assertRaises(DeliveryError) as caught:
                    WebhookSender(settings(NOTIFY_WEBHOOK_URL=url)).send(incident())
                self.assertEqual((target.bodies, target.gets), ([], []), "nothing at all may reach the redirect target")
                self.assertFalse(caught.exception.retryable)

    def test_an_unreachable_webhook_is_a_retryable_error_that_names_no_url(self):
        with self.assertRaises(DeliveryError) as caught:
            WebhookSender(settings(NOTIFY_WEBHOOK_URL="http://127.0.0.1:1/secret-path")).send(incident())
        self.assertTrue(caught.exception.retryable)
        self.assertNotIn("secret-path", str(caught.exception))

    def test_senders_exist_only_for_configured_channels(self):
        self.assertEqual(set(notify.make_senders(settings())), {"email", "webhook"})
        self.assertEqual(set(notify.make_senders(settings(NOTIFY_WEBHOOK_URL=""))), {"email"})
        self.assertEqual(notify.make_senders(Settings.from_env({})), {})


class NaiveDatetimeTests(unittest.TestCase):
    """MongoDB returns naive datetimes that are UTC. They must never be read as local time."""

    def test_naive_values_are_formatted_as_utc_whatever_the_machine_timezone(self):
        import os
        import time
        before = os.environ.get("TZ")
        os.environ["TZ"] = "Asia/Tokyo"
        time.tzset()
        try:
            self.assertEqual(notify._iso(datetime(2026, 12, 9, 12, 0)), "2026-12-09T12:00:00Z")
            links = notify.links("http://x", incident(window_start=datetime(2026, 12, 9, 12, 0), window_end=datetime(2026, 12, 9, 12, 5)))
            self.assertIn("from=2026-12-09T12%3A00%3A00Z", links["search"])
        finally:
            os.environ.pop("TZ") if before is None else os.environ.__setitem__("TZ", before)
            time.tzset()


if __name__ == "__main__":
    unittest.main()
