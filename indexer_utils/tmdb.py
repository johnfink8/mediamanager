from typing import Any, Dict, List, Optional

import requests
from decouple import config


def _auth_headers() -> dict:
    api_key = config("TMDB_API_KEY")
    return {
        "accept": "application/json",
        "Authorization": f"Bearer {api_key}",
    }


def get_movie_id(imdb_id: str) -> Optional[str]:
    url = f"https://api.themoviedb.org/3/find/{imdb_id}?external_source=imdb_id"
    response = requests.get(url, headers=_auth_headers())
    results = response.json()["movie_results"]
    if results:
        return results[0]["id"]
    return None


def get_movie_director(movie_id: int) -> Optional[str]:
    """Return the primary director name for a TMDB movie, or None.

    For multi-director films, returns the first Director credit (TMDB
    typically lists co-directors in alphabetical order).
    """
    url = f"https://api.themoviedb.org/3/movie/{movie_id}/credits?language=en-US"
    response = requests.get(url, headers=_auth_headers())
    crew = response.json().get("crew") or []
    for member in crew:
        if member.get("job") == "Director":
            name = member.get("name")
            if name:
                return str(name)
    return None


def get_tv_id(tvdb_id: str) -> Optional[str]:
    url = f"https://api.themoviedb.org/3/find/{tvdb_id}?external_source=tvdb_id"
    response = requests.get(url, headers=_auth_headers())
    results = response.json().get("tv_results", [])
    if results:
        return results[0]["id"]
    return None


def get_tv_cast(tv_id: int, n: int = 10) -> List[str]:
    url = f"https://api.themoviedb.org/3/tv/{tv_id}/credits?language=en-US"
    response = requests.get(url, headers=_auth_headers())
    response = response.json()
    if not response.get("cast"):
        print("cast not found", response, tv_id)
    return [cast["name"] for cast in response["cast"][:n]]


def find_tmdb_id(item_type: str, uid: str) -> Optional[int]:
    """TMDB id for a catalog uid (IMDb id for movies, TVDB id for series).

    None when TMDB has no match; raises on transport or HTTP errors.
    """
    source = "imdb_id" if item_type == "mv" else "tvdb_id"
    resp = requests.get(
        f"https://api.themoviedb.org/3/find/{uid}",
        headers=_auth_headers(),
        params={"external_source": source},
        timeout=20,
    )
    resp.raise_for_status()
    hits = resp.json().get("movie_results" if item_type == "mv" else "tv_results")
    return int(hits[0]["id"]) if hits else None


def get_title_record(item_type: str, tmdb_id: int) -> Dict[str, Any]:
    """TMDB's full record for a title, with credits and external ids appended."""
    kind = "movie" if item_type == "mv" else "tv"
    resp = requests.get(
        f"https://api.themoviedb.org/3/{kind}/{tmdb_id}",
        headers=_auth_headers(),
        params={"append_to_response": "credits,external_ids", "language": "en-US"},
        timeout=20,
    )
    resp.raise_for_status()
    data: Dict[str, Any] = resp.json()
    return data
