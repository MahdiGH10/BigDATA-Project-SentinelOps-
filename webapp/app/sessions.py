"""Opaque browser sessions with a fixed Redis lifetime."""
import json
import re
import secrets

from flask import Flask, Request, Response
from flask.sessions import SecureCookieSession, SessionInterface
from redis.exceptions import RedisError

from .extensions import cache


class RedisSession(SecureCookieSession):
    sid: str | None = None
    unavailable = False

    def revoke(self) -> None:
        if self.sid:
            cache().delete("session:" + self.sid)
            self.sid = None
        self.clear()


class RedisSessions(SessionInterface):
    def open_session(self, app: Flask, request: Request) -> RedisSession:
        sid = request.cookies.get(self.get_cookie_name(app), "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", sid):
            return RedisSession()
        try:
            raw = cache().get("session:" + sid)
            if raw:
                data = json.loads(raw)
                if isinstance(data, dict):
                    current = RedisSession(data)
                    current.sid = sid
                    return current
        except (RedisError, ValueError, TypeError):
            current = RedisSession()
            current.unavailable = True
            return current
        return RedisSession()

    def save_session(self, app: Flask, session: RedisSession, response: Response) -> None:
        if session.accessed:
            response.vary.add("Cookie")
        if not session.modified or session.unavailable:
            return
        name = self.get_cookie_name(app)
        flags = dict(path=self.get_cookie_path(app), domain=self.get_cookie_domain(app),
                     secure=self.get_cookie_secure(app), httponly=self.get_cookie_httponly(app),
                     samesite=self.get_cookie_samesite(app))
        try:
            if not session:
                session.revoke()
                response.delete_cookie(name, **flags)
                return
            payload = json.dumps(dict(session))
            if session.sid:
                if not cache().set("session:" + session.sid, payload, xx=True, keepttl=True):
                    response.delete_cookie(name, **flags)
                    self.fail(app, response)
                return
            sid = secrets.token_urlsafe(32)
            if not cache().set("session:" + sid, payload, nx=True,
                               ex=int(app.permanent_session_lifetime.total_seconds())):
                self.fail(app, response)
                return
            session.sid = sid
            response.set_cookie(name, sid, expires=self.get_expiration_time(app, session), **flags)
        except RedisError:
            self.fail(app, response)

    @staticmethod
    def fail(app: Flask, response: Response) -> None:
        response.status_code = 503
        response.content_type = "application/json"
        response.set_data(app.json.dumps({"error": "Service Unavailable", "detail": "Session store unavailable"}))
