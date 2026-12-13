# UI Design

**Goal:** A hybrid of Feishin / Spotify (library browsing + modern player) and Audacity (precise track editing / waveform).  
The interface should feel like a music player first, with professional capture and review tools second.

Reference: [Feishin](https://github.com/jeffvli/feishin) sidebar and library navigation, Spotify Now Playing bar and album view, Audacity multi-track / boundary editing.

---

## High-level layout

```
┌────────────────────────────────────────────────────────────────────────────┐
│  [Sidebar]          │  [Main content area]                                 │
│                     │                                                      │
│  Library (expandable)│  Home / Albums / Tracks / Album detail /            │
│  ├─ Home            │  Recording studio / Track review / Activity /        │
│  ├─ Favorites       │  Settings                                            │
│  ├─ Albums          │                                                      │
│  ├─ Tracks          │                                                      │
│  ├─ Album Artists   │                                                      │
│  ├─ Artists         │                                                      │
│  └─ Genres          │                                                      │
│                     │                                                      │
│  ─────────────────  │                                                      │
│  Recording studio   │                                                      │
│  Track review       │                                                      │
│  Activity           │                                                      │
│  Settings           │                                                      │
└─────────────────────┴──────────────────────────────────────────────────────┘
┌────────────────────────────────────────────────────────────────────────────┐
│  Player bar (always visible)                                               │
│  art | title / artist | ◀ ▶ ⏸ | 1:05 ████████░░░ 4:16 | volume | queue    │
└────────────────────────────────────────────────────────────────────────────┘
```

- **Left sidebar** (collapsible to icons, Feishin-style).
- **Main content** is a stack / router of views.
- **Bottom player bar** is persistent (Spotify / Feishin).

---

## 1. Sidebar

### Structure (Feishin-inspired)

**Library section** (accordion, open by default):

| Item            | Icon suggestion | View shown                          |
|-----------------|-----------------|-------------------------------------|
| Home            | home            | Recent activity, recently added, continue listening |
| Favorites       | heart           | Liked tracks / albums               |
| Albums          | disc            | Grid or list of albums              |
| Tracks          | music-note      | Flat track table (current Library)  |
| Album Artists   | users           | Artists credited as album artist    |
| Artists         | user            | All artists                         |
| Genres          | tag             | Genre browser                       |

**App section** (always visible below):

- Recording studio
- Track review
- Activity
- Settings

### Behaviour

- Sidebar width ~220 px expanded, ~56 px collapsed (icons only).
- Clicking a Library item switches the main content to that view.
- Active item has left accent border + raised background (matches current theme).
- Optional: small album art for the currently playing track at the bottom of the sidebar (Feishin does this).

---

## 2. Player bar (bottom, always present)

Inspired by Spotify / Feishin screenshots provided by the user.

### Left
- Album art (or placeholder) – clickable → jump to album
- Title (bold)
- Artist (muted) – clickable → jump to artist

### Centre
- Transport: Previous · Play/Pause · Next · (optional Shuffle / Repeat icons)
- Progress bar with elapsed / remaining time
- Scrubbing supported

### Right
- Volume slider + mute
- Queue button (opens a slide-over or popover queue list)
- Optional: lyrics toggle, output device selector (already present)

**Visual notes**
- Dark surface matching current `SURFACE` colour.
- Accent colour on progress and primary buttons (keep `#f2a33a` or switch to a cooler green/blue if preferred).
- Height ~72–80 px.
- Keyboard: Space = play/pause, ←/→ seek, Ctrl+↑/↓ volume.

---

## 3. Library views

### Home
- Recently played / exported sessions
- Recently added albums
- Quick actions: “Continue last recording”, “New capture”

### Albums
- Grid of cover art (or generated placeholders) with album title + artist underneath.
- Click → Album detail view.

### Album detail (Spotify-style)
- Large cover + title + artist + year + track count + total duration
- Play / Shuffle / Add to queue buttons
- Track list with columns: # · Title · Plays (or source) · Duration
- Green checkmarks for already-in-library or “liked” if we add favourites later.

### Tracks
- Current table view (Title, Artist, Album, Time, Source)
- Search bar remains at the top.
- Multi-select + Play / Play next / Add to queue.

### Album Artists / Artists / Genres
- Simple list or grid that filters into the Tracks or Albums view.

---

## 4. Recording studio & Track review (Audacity influence)

These two pages keep their current purpose but should feel more like a professional editor.

### Recording studio
- Large level meters + peak hold
- Device / sample-rate / bit-depth selectors
- Big Record / Pause / Stop / Marker buttons
- Optional live waveform scrolling (future)

### Track review
- Multi-track or single long waveform with draggable boundaries (Audacity-style)
- Zoom, scroll, snap-to-silence
- Suggest splits button (already exists)
- Inline rename, play from selection, merge / split
- Export preview with naming template

Keep the existing keyboard shortcuts (M = marker, Space = play, etc.).

---

## 5. Theme & visual language

Stay close to the current dark theme:

| Token       | Current value | Notes                          |
|-------------|---------------|--------------------------------|
| Background  | `#121417`     | Keep                           |
| Surface     | `#1b1e23`     | Sidebar + player bar           |
| Raised      | `#252a31`     | Selected items, cards          |
| Border      | `#343b45`     |                                |
| Text        | `#e8eaed`     |                                |
| Muted       | `#9aa3ae`     |                                |
| Accent      | `#f2a33a`     | Orange – distinctive; or adopt a Spotify-like green if desired |

- Use rounded corners (4–8 px) consistently.
- Subtle hover states and focus rings for accessibility.
- Prefer icons + short labels in the sidebar (Feishin pattern).

---

## 6. Implementation notes (Qt / PySide6)

Current structure already has:

- `MainWindow` with left `QListWidget` nav + `QStackedWidget` + bottom `PlayerBar`
- `LibraryPage`, `RecordingPage`, `ReviewPage`, `ActivityPage`, `SettingsPage`

### Suggested changes

1. **Replace the flat `QListWidget` nav** with a custom sidebar widget that supports:
   - Expandable “Library” section (QTreeWidget or custom accordion)
   - Icons (use `qtawesome` or bundled SVGs)
   - Collapse to icon-only mode

2. **LibraryPage becomes a container** that switches internal views:
   - `HomeView`, `AlbumsView`, `TracksView`, `AlbumDetailView`, etc.
   - Or keep a single page and use a secondary stack / router.

3. **PlayerBar** – enhance to match the Spotify layout:
   - Add album art thumbnail
   - Better transport icons
   - Queue popover

4. **New data queries** needed in `library/db.py`:
   - List distinct albums / artists / genres
   - Favourites table (future)
   - Recently played / added

5. **Theme** – extend `theme.py` with styles for the new sidebar tree, album cards, and album-detail header.

---

## 7. Phased rollout

| Phase | Deliverable |
|-------|-------------|
| A     | Expandable Library sidebar (Home / Albums / Tracks / Album Artists / Artists / Genres) + keep existing Tracks table |
| B     | Album grid + Album detail view |
| C     | Improved PlayerBar (art, cleaner transport, queue popover) |
| D     | Home view + Favourites |
| E     | Waveform improvements in Track review (Audacity feel) |

---

## 8. Open questions

- Keep the current orange accent or switch to a cooler green/blue closer to Feishin/Spotify?
- Do we want a right-hand sidebar for queue + lyrics (like current LibraryPage) or move queue into a player-bar popover?
- Should “Recording studio” and “Track review” stay top-level in the sidebar, or move under a “Capture” group?

Feedback on the above will drive the concrete widget changes.
