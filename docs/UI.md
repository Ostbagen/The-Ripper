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

## 1. Sidebar ✅ Implemented

### Structure (Feishin-inspired)

**Library section** (accordion, open by default):

| Item            | View shown                          |
|-----------------|-------------------------------------|
| Home            | Recently added tracks               |
| Favorites       | Placeholder (coming soon)           |
| Albums          | Grid of album cards                 |
| Tracks          | Flat track table                    |
| Album Artists   | List of album artists               |
| Artists         | List of artists                     |
| Genres          | Placeholder until metadata phase    |

**App section** (always visible below):

- Recording studio
- Track review
- Activity
- Settings

### Behaviour

- Sidebar width 220 px expanded, 56 px collapsed (`Ctrl+B` or « button).
- Active item has left accent border + raised background.
- Mini now-playing strip at the bottom of the sidebar (updates from player).

---

## 2. Player bar ✅ Implemented (v1)

Inspired by Spotify / Feishin.

### Left
- Album art placeholder (♪)
- Title (bold)
- Artist (muted)

### Centre
- Transport: Previous · Play/Pause · Next · Stop
- Progress bar with elapsed / remaining time
- Scrubbing supported

### Right
- Volume slider
- Output device selector
- Queue button (placeholder for future popover)

**Keyboard:** Space = play/pause, `Ctrl+B` = toggle sidebar.

---

## 3. Library views ✅ Partial

| View            | Status                                      |
|-----------------|---------------------------------------------|
| Home            | Recently added list                         |
| Favorites       | Placeholder                                 |
| Albums          | Card grid, click filters to Tracks          |
| Tracks          | Full table + play / queue actions           |
| Album Artists   | Sorted list → filters Tracks                |
| Artists         | Sorted list → filters Tracks                |
| Genres          | Placeholder (needs genre column)            |

Queue + Lyrics panel remain on the right of the library area.

---

## 4. Recording studio & Track review (Audacity influence)

These two pages keep their current purpose. Waveform improvements are still future work.

---

## 5. Theme ✅ Updated

Stays close to the original dark theme with expanded styles for:

- Sidebar tree + now-playing strip
- Player bar transport buttons
- Album cards
- Refined spacing, radius and hover states

Accent remains `#f2a33a` (warm orange).

---

## 6. Implementation notes

New / changed files:

- `src/ripper/ui/sidebar.py` — expandable Feishin-style nav
- `src/ripper/ui/playback.py` — Spotify-style player bar
- `src/ripper/ui/main_window.py` — wires sidebar + multi-view routing
- `src/ripper/ui/pages.py` — multi-view LibraryPage + AlbumCard
- `src/ripper/ui/theme.py` — expanded styles

---

## 7. Phased rollout

| Phase | Deliverable                                      | Status      |
|-------|--------------------------------------------------|-------------|
| A     | Expandable Library sidebar                       | ✅ Done     |
| B     | Album grid + basic album → tracks navigation     | ✅ Done     |
| C     | Improved PlayerBar                               | ✅ Done (v1)|
| D     | Home view + Favorites                            | Partial     |
| E     | Real album detail page (Spotify-style header)    | Next        |
| F     | Waveform improvements in Track review            | Later       |
| G     | Cover art loading + queue popover                | Later       |

---

## 8. Open questions

- Keep the current orange accent or switch to a cooler green/blue closer to Feishin/Spotify?
- Do we want a right-hand sidebar for queue + lyrics or move queue into a player-bar popover?
- Should “Recording studio” and “Track review” stay top-level in the sidebar, or move under a “Capture” group?
