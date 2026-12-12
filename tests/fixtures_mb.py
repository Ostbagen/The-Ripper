"""Hand-written MusicBrainz and Cover Art Archive responses.

These follow the documented field names; they were NOT recorded from the live
services, which are unreachable from the development sandbox.
"""

SEARCH = {
    "created": "2026-12-12T10:00:00.000Z",
    "count": 2,
    "offset": 0,
    "releases": [
        {
            "id": "11111111-1111-4111-8111-111111111111",
            "score": 100,
            "title": "Night Signals",
            "status": "Official",
            "artist-credit": [
                {
                    "name": "The Test Band",
                    "joinphrase": "",
                    "artist": {
                        "id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                        "name": "The Test Band",
                    },
                }
            ],
            "date": "1977-05-01",
            "country": "GB",
            "track-count": 10,
            "label-info": [{"catalog-number": "TST 1", "label": {"name": "Test Records"}}],
            "media": [{"format": '12" Vinyl', "track-count": 10}],
        },
        {
            "id": "22222222-2222-4222-8222-222222222222",
            "score": 90,
            "title": "Night Signals (reissue)",
            "artist-credit": [{"name": "The Test Band", "joinphrase": ""}],
            "date": "2011",
            "country": "XE",
            "track-count": 12,
            "media": [{"format": "CD", "track-count": 12}],
        },
    ],
}


def _tracks(prefix_letters, lengths_ms, start=1):
    out = []
    for i, (letter, length) in enumerate(zip(prefix_letters, lengths_ms, strict=True)):
        n = start + i
        out.append(
            {
                "id": f"{n:08d}-0000-4000-8000-000000000001",
                "position": n,
                "number": letter,
                "title": f"Song {n}",
                "length": length,
                "artist-credit": [{"name": "The Test Band", "joinphrase": ""}],
                "recording": {
                    "id": f"{n:08d}-0000-4000-8000-000000000002",
                    "title": f"Song {n}",
                    "length": length,
                },
            }
        )
    return out


LENGTHS = [215000, 187000, 242000, 198000, 260000, 176000, 233000, 205000, 191000, 288000]
LETTERS = ["A1", "A2", "A3", "A4", "A5", "B1", "B2", "B3", "B4", "B5"]

RELEASE = {
    "id": "11111111-1111-4111-8111-111111111111",
    "title": "Night Signals",
    "status": "Official",
    "date": "1977-05-01",
    "country": "GB",
    "barcode": "5012345678900",
    "artist-credit": [
        {
            "name": "The Test Band",
            "joinphrase": "",
            "artist": {"id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", "name": "The Test Band"},
        }
    ],
    "release-group": {"id": "33333333-3333-4333-8333-333333333333", "primary-type": "Album"},
    "label-info": [{"catalog-number": "TST 1", "label": {"name": "Test Records"}}],
    "media": [
        {
            "position": 1,
            "format": '12" Vinyl',
            "track-count": 10,
            "tracks": _tracks(LETTERS, LENGTHS),
        }
    ],
}

ARTWORK = {
    "release": "https://musicbrainz.org/release/11111111-1111-4111-8111-111111111111",
    "images": [
        {
            "approved": True,
            "back": False,
            "comment": "",
            "edit": 1,
            "front": False,
            "id": "9001",
            "image": "http://coverartarchive.org/release/x/9001.jpg",
            "thumbnails": {
                "250": "http://coverartarchive.org/release/x/9001-250.jpg",
                "500": "http://coverartarchive.org/release/x/9001-500.jpg",
            },
            "types": ["Back"],
        },
        {
            "approved": True,
            "back": False,
            "comment": "",
            "edit": 2,
            "front": True,
            "id": "9002",
            "image": "http://coverartarchive.org/release/x/9002.png",
            "thumbnails": {"500": "http://coverartarchive.org/release/x/9002-500.png"},
            "types": ["Front"],
        },
    ],
}
