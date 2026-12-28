"""Adds use the root folder and quality profile the live Radarr/Sonarr reports."""

import json
from typing import Any, Callable, Dict, List

import pytest
import requests
from strawberry.relay import GlobalID

from indexer_utils import schema
from indexer_utils.arr import raise_request_error
from indexer_utils.models import IgnoreItem
from indexer_utils.session import db_session
from indexer_utils.sonarr_utils import add_series
from indexer_utils.vid_utils import addMovie

PROFILES = [{"id": 5, "name": "Ultra-HD"}, {"id": 41, "name": "Wanted"}]


class FakeArr:
    """Answers the *arr HTTP API and records what gets posted to it."""

    def __init__(self, routes: Dict[str, Any]) -> None:
        self.routes = routes
        self.posts: List[Dict[str, Any]] = []
        self.post_status = 201
        self.post_body: Any = {"id": 1}

    def get(self, _session: Any, url: str, **_kwargs: Any) -> requests.Response:
        return _response(200, self.routes[url.split("/api/v3/")[1]])

    def post(self, _session: Any, _url: str, **kwargs: Any) -> requests.Response:
        self.posts.append(kwargs["json"])
        return _response(self.post_status, self.post_body)


def _response(status: int, body: Any) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode()
    return response


@pytest.fixture
def arr(monkeypatch: pytest.MonkeyPatch) -> FakeArr:
    for app in ("SONARR", "RADARR"):
        monkeypatch.setenv(f"{app}_URL", "http://arr/api/v3")
        monkeypatch.setenv(f"{app}_APIKEY", "test")
        monkeypatch.setenv(f"{app}_ROOT_FOLDER", "/media/wanted")
        monkeypatch.setenv(f"{app}_QUALITY_PROFILE", "Wanted")
    fake = FakeArr(
        {
            "rootfolder": [
                {"path": "/media/other", "accessible": True},
                {"path": "/media/wanted", "accessible": True},
            ],
            "qualityprofile": PROFILES,
            "series/lookup": [
                {
                    "title": "Show",
                    "tvdbId": 7,
                    "seasons": [{"seasonNumber": 1, "monitored": False}],
                }
            ],
            "movie/lookup/imdb": {"title": "Movie", "imdbId": "tt7"},
        }
    )
    monkeypatch.setattr(requests.Session, "get", lambda s, u, **k: fake.get(s, u, **k))
    monkeypatch.setattr(
        requests.Session, "post", lambda s, u, **k: fake.post(s, u, **k)
    )
    return fake


ADDERS = pytest.mark.parametrize(
    ("add", "uid"), [(add_series, "7"), (addMovie, "tt7")], ids=["tv", "movie"]
)


@ADDERS
def test_add_uses_configured_folder_and_profile_id(
    arr: FakeArr, add: Callable[[str], None], uid: str
) -> None:
    add(uid)

    assert len(arr.posts) == 1
    assert arr.posts[0]["rootFolderPath"] == "/media/wanted"
    assert arr.posts[0]["qualityProfileId"] == 41
    assert arr.posts[0]["monitored"] is True


@ADDERS
@pytest.mark.parametrize(
    ("route", "body", "message"),
    [
        (
            "rootfolder",
            [{"path": "/media/other", "accessible": True}],
            r"no root folder '/media/wanted'; it has \['/media/other'\]",
        ),
        (
            "rootfolder",
            [{"path": "/media/wanted", "accessible": False}],
            "can't access its root folder '/media/wanted'",
        ),
        (
            "qualityprofile",
            [{"id": 5, "name": "Ultra-HD"}],
            r"no quality profile 'Wanted'; it has \['Ultra-HD'\]",
        ),
    ],
    ids=["folder-missing", "folder-inaccessible", "profile-missing"],
)
def test_add_refuses_an_unusable_target(
    arr: FakeArr,
    add: Callable[[str], None],
    uid: str,
    route: str,
    body: List[Dict[str, Any]],
    message: str,
) -> None:
    arr.routes[route] = body

    with pytest.raises(ValueError, match=message):
        add(uid)

    assert arr.posts == []


@ADDERS
def test_add_reports_why_the_app_rejected_it(
    arr: FakeArr, add: Callable[[str], None], uid: str
) -> None:
    arr.post_status = 400
    arr.post_body = [{"errorMessage": "Already added"}, {"errorMessage": "Bad path"}]

    with pytest.raises(
        ValueError, match="rejected the request: Already added; Bad path"
    ):
        add(uid)


@ADDERS
def test_add_fails_when_the_reply_is_not_the_new_item(
    arr: FakeArr, add: Callable[[str], None], uid: str
) -> None:
    arr.post_status = 200
    arr.post_body = [{"id": 1}, {"id": 2}]

    with pytest.raises(ValueError, match="didn't confirm the add"):
        add(uid)


@pytest.mark.parametrize(
    ("add", "uid", "route", "empty", "message"),
    [
        (add_series, "7", "series/lookup", [], "no series for tvdb 7"),
        (addMovie, "tt7", "movie/lookup/imdb", None, "no movie for tt7"),
    ],
    ids=["tv", "movie"],
)
def test_add_reports_an_unknown_title(
    arr: FakeArr,
    add: Callable[[str], None],
    uid: str,
    route: str,
    empty: Any,
    message: str,
) -> None:
    arr.routes[route] = empty

    with pytest.raises(ValueError, match=message):
        add(uid)

    assert arr.posts == []


def test_rejected_lookup_keeps_its_status_and_body() -> None:
    with pytest.raises(Exception) as caught:
        raise_request_error("Radarr", "get", 400, '[{"errorMessage": "Bad term"}]')

    assert not isinstance(caught.value, ValueError)
    assert caught.value.args == (400, '[{"errorMessage": "Bad term"}]')


async def test_bulk_accept_reports_failed_adds_and_keeps_them_open(
    arr: FakeArr,
) -> None:
    arr.routes["qualityprofile"] = []
    await IgnoreItem.create(
        item_type="tv",
        uid="7",
        title="Show",
        shown=True,
        ignore=False,
        attributes={"ai": {"value": True}},
    )

    result = await schema.schema.execute(
        """mutation Bulk($input: AcceptAllRecommendedInput!) {
            acceptAllRecommended(data: $input) { addedCount failures }
        }""",
        variable_values={
            "input": {"ids": [str(GlobalID("IgnoreItem", "1"))], "itemType": "tv"}
        },
    )

    assert not result.errors
    assert result.data == {
        "acceptAllRecommended": {
            "addedCount": 0,
            "failures": ["Show: Sonarr has no quality profile 'Wanted'; it has []"],
        }
    }
    async with db_session() as session:
        row = await session.get(IgnoreItem, 1)
        assert row and not row.added and not row.ignore


async def test_bulk_accept_adds_recommended_and_ignores_screened_titles(
    arr: FakeArr,
) -> None:
    for item_type, uid, ai in (
        ("mv", "tt7", {"value": True}),
        ("tv", "7", {"value": True}),
        ("mv", "tt8", {"screened_out": True, "value": None}),
    ):
        await IgnoreItem.create(
            item_type=item_type,
            uid=uid,
            title=uid,
            shown=True,
            ignore=False,
            attributes={"ai": ai},
        )

    result = await schema.schema.execute(
        """mutation Bulk($input: AcceptAllRecommendedInput!) {
            acceptAllRecommended(data: $input) { addedCount ignoredCount failures }
        }""",
        variable_values={
            "input": {
                "ids": [str(GlobalID("IgnoreItem", str(n))) for n in (1, 2, 3)],
                "itemType": "mv",
            }
        },
    )

    assert not result.errors
    assert result.data == {
        "acceptAllRecommended": {"addedCount": 2, "ignoredCount": 1, "failures": []}
    }
    assert [post["title"] for post in arr.posts] == ["Movie", "Show"]
    async with db_session() as session:
        rows = [await session.get(IgnoreItem, n) for n in (1, 2, 3)]
        assert [(r.added, r.ignore) for r in rows if r] == [
            (True, True),
            (True, True),
            (False, True),
        ]
