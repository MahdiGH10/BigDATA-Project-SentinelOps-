"""Lazy clients for Elasticsearch, MongoDB and Redis (one per process, short timeouts)."""
import redis
from elasticsearch import Elasticsearch
from flask import current_app
from pymongo import MongoClient

_clients: dict = {}


def es() -> Elasticsearch:
    if "es" not in _clients:
        _clients["es"] = Elasticsearch(current_app.config["ES_URL"], request_timeout=3)
    return _clients["es"]


def mongo():
    if "mongo" not in _clients:
        _clients["mongo"] = MongoClient(current_app.config["MONGO_URL"], serverSelectionTimeoutMS=2000)
    return _clients["mongo"][current_app.config["MONGO_DB"]]


def cache() -> redis.Redis:
    if "redis" not in _clients:
        _clients["redis"] = redis.Redis.from_url(
            current_app.config["REDIS_URL"], socket_timeout=2, decode_responses=True
        )
    return _clients["redis"]
