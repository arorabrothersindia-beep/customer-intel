"""HTTP fakes for source adapters: a recording httpx.MockTransport with canned API answers."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import httpx

Handler = Callable[[httpx.Request], httpx.Response]


@dataclass
class Recorder:
    requests: list[httpx.Request] = field(default_factory=list[httpx.Request])

    def everything_sent(self) -> str:
        """URL, headers and body of every request, for leak checks."""
        parts: list[str] = []
        for r in self.requests:
            parts.append(str(r.url))
            parts.extend(f"{k}: {v}" for k, v in r.headers.items())
            parts.append(r.content.decode("utf-8", "replace"))
        return "\n".join(parts)


def client(handler: Handler, recorder: Recorder | None = None) -> httpx.Client:
    rec = recorder or Recorder()

    def wrapped(request: httpx.Request) -> httpx.Response:
        rec.requests.append(request)
        return handler(request)

    return httpx.Client(transport=httpx.MockTransport(wrapped))


def json_response(data: Any, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=data)


# --- YouTube Data API -----------------------------------------------------------------------

CHANNEL = {
    "id": "UC1234567890abcdefghijAB",
    "snippet": {
        "title": "Acme Jewels",
        "description": "Fine jewellery from San Francisco.",
        "country": "US",
    },
    "statistics": {"subscriberCount": "1200", "videoCount": "3", "hiddenSubscriberCount": False},
    "contentDetails": {"relatedPlaylists": {"uploads": "UU1234567890abcdefghijAB"}},
}


def youtube_video(video_id: str, published: str, title: str) -> dict[str, Any]:
    return {
        "id": video_id,
        "snippet": {
            "publishedAt": published,
            "title": title,
            "description": f"{title} #Bridal #diamonds",
            "thumbnails": {"medium": {"url": f"https://i.ytimg.com/vi/{video_id}/mq.jpg"}},
        },
        "statistics": {"viewCount": "100", "likeCount": "7", "commentCount": "2"},
    }


def youtube_api(
    videos: list[dict[str, Any]], *, channel: dict[str, Any] | None = CHANNEL
) -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        path = urlsplit(str(request.url)).path.rsplit("/", 1)[-1]
        query = parse_qs(urlsplit(str(request.url)).query)
        if path == "channels":
            return json_response({"items": [channel] if channel else []})
        if path == "playlistItems":  # the uploads playlist lists newest first
            limit = int(query.get("maxResults", ["50"])[0])
            newest = sorted(videos, key=lambda v: v["snippet"]["publishedAt"], reverse=True)
            return json_response(
                {"items": [{"contentDetails": {"videoId": v["id"]}} for v in newest][:limit]}
            )
        if path == "videos":
            wanted = set(query["id"][0].split(","))
            return json_response({"items": [v for v in videos if v["id"] in wanted]})
        return json_response({"error": {"code": 404}}, 404)

    return handle


# --- Apify-style provider -------------------------------------------------------------------

IG_PROFILE = {
    "username": "acmejewels",
    "fullName": "Acme Jewels",
    "biography": "Handmade rings | acme-jewels.test",
    "externalUrl": "https://acme-jewels.test/",
    "followersCount": 5400,
    "postsCount": 320,
    "private": False,
    "isBusinessAccount": True,
    "businessCategoryName": "Jewelry/Watches",
    "latestPosts": [{"timestamp": "2026-10-01T10:00:00.000Z"}],
}


def ig_post(shortcode: str, timestamp: str, caption: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": f"id-{shortcode}",
        "shortCode": shortcode,
        "url": f"https://www.instagram.com/p/{shortcode}/",
        "timestamp": timestamp,
        "caption": caption,
        "hashtags": ["bridal", "Diamonds"],
        "likesCount": 40,
        "commentsCount": 3,
        "type": "Image",
        "displayUrl": f"https://cdn.example/{shortcode}.jpg",
        **extra,
    }


def provider_api(routes: dict[str, Any | Callable[[dict[str, Any]], httpx.Response]]) -> Handler:
    """routes: actor id -> list of items, or a callable(input) returning a response."""

    def handle(request: httpx.Request) -> httpx.Response:
        actor = urlsplit(str(request.url)).path.split("/acts/")[1].split("/")[0]
        body: dict[str, Any] = json.loads(request.content or b"{}")
        route = routes.get(actor)
        if route is None:
            return json_response({"error": "actor not found"}, 404)
        if callable(route):
            respond = cast(Callable[[dict[str, Any]], httpx.Response], route)
            return respond(body)
        return json_response(route, 201)

    return handle


def provider_config_json(actors: dict[str, str], price: str = "4") -> str:
    inputs = {
        "instagram_profile": {"usernames": ["{handle}"]},
        "instagram_posts": {"username": ["{handle}"], "resultsLimit": "{limit}"},
        "facebook_profile": {"startUrls": [{"url": "{url}"}]},
        "facebook_posts": {"startUrls": [{"url": "{url}"}], "resultsLimit": "{limit}"},
    }
    return json.dumps(
        {
            "kind": "apify",
            "token": "test-token-abc",
            "inr_per_1000_results": price,
            "actors": {key: {"id": actor, "input": inputs[key]} for key, actor in actors.items()},
        }
    )
