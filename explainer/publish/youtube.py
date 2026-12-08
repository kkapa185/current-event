"""Optional upload to YouTube (Data API v3, OAuth installed-app flow).

Setup once: create an OAuth client (Desktop app) in Google Cloud, enable the YouTube Data API,
save the client JSON at YOUTUBE_CLIENT_SECRETS, then run `explainer youtube-auth` on a machine with
a browser; the token is stored at YOUTUBE_TOKEN_FILE and refreshed automatically afterwards.
Uploads are private (or scheduled) by default: a human can review before anything goes public."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from explainer import config
from explainer.run_state import log

SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.force-ssl"]


def _credentials(interactive: bool = False):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    token = Path(config.YOUTUBE_TOKEN_FILE)
    creds = Credentials.from_authorized_user_file(str(token), SCOPES) if token.exists() else None
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    if not creds or not creds.valid:
        if not interactive:
            raise RuntimeError("YouTube not authorised: run `explainer youtube-auth` once")
        from google_auth_oauthlib.flow import InstalledAppFlow
        flow = InstalledAppFlow.from_client_secrets_file(config.YOUTUBE_CLIENT_SECRETS, SCOPES)
        creds = flow.run_local_server(port=0)
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_text(creds.to_json())
    return creds


def authorise() -> None:
    _credentials(interactive=True)
    log("youtube: authorised")


def upload(video: Path, meta: dict, thumbnail: Path | None, captions: Path | None) -> str:
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload
    yt = build("youtube", "v3", credentials=_credentials(), cache_discovery=False)
    status = {"privacyStatus": config.YOUTUBE_PRIVACY, "selfDeclaredMadeForKids": False,
              "containsSyntheticMedia": True}
    if config.YOUTUBE_PUBLISH_DELAY_HOURS > 0:
        when = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=config.YOUTUBE_PUBLISH_DELAY_HOURS)
        status.update({"privacyStatus": "private", "publishAt": when.strftime("%Y-%m-%dT%H:%M:%SZ")})
    body = {"snippet": {"title": meta["title"], "description": meta["description"], "tags": meta.get("tags", []),
                        "categoryId": meta.get("category_id", "27"), "defaultLanguage": "en",
                        "defaultAudioLanguage": "en"},
            "status": status}
    req = yt.videos().insert(part="snippet,status", body=body,
                             media_body=MediaFileUpload(str(video), chunksize=16 * 1024 * 1024, resumable=True))
    resp = None
    while resp is None:
        st, resp = req.next_chunk()
        if st:
            log(f"youtube: upload {int(st.progress() * 100)}%")
    vid = resp["id"]
    if thumbnail and thumbnail.exists():
        yt.thumbnails().set(videoId=vid, media_body=MediaFileUpload(str(thumbnail))).execute()
    if captions and captions.exists():
        yt.captions().insert(part="snippet", body={"snippet": {"videoId": vid, "language": "en", "name": "English"}},
                             media_body=MediaFileUpload(str(captions))).execute()
    log(f"youtube: uploaded https://youtu.be/{vid} ({status['privacyStatus']})")
    return vid
