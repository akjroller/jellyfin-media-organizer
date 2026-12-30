# Organize a folder

`jmo organize` takes a folder of movies, shows, or both and sorts it into the
layout Jellyfin scans best.

```text
jmo organize "D:\Media"
```

It lists what would move, asks once, moves the files, and prints the folders to
add in Jellyfin under Dashboard > Libraries. You can also run `jmo` on its own
and paste the folder when it asks.

| Option | What it does |
| --- | --- |
| `--dry-run` | Show the moves and stop |
| `--to FOLDER` | Put the library in another folder on the same drive |
| `--yes` | Move without asking, for scheduled runs |
| `--offline` | Don't look shows up online |
| `--skip PATH` | Leave a file or folder alone; can be repeated |
| `--move-torrents` | Also move files that qBittorrent still uses |
| `--state-dir FOLDER` | Keep lookups and undo records somewhere else |

## Where files go

```text
Media/
  Movies/
    Example Movie (1999)/
      Example Movie (1999).mkv
      Example Movie (1999).en.srt
      poster.jpg
      trailers/...
  Shows/
    Example Show (2015)/
      tvshow.nfo
      Season 01/
        Example Show (2015) S01E01 - Pilot.mkv
```

- An existing library folder such as `Films`, `TV Shows`, `Anime`, or
  `Kids Movies` is used instead of creating a new one, and what is already
  inside it stays inside it.
- If the folder you point at is itself called something like `Movies` or
  `TV Shows`, its titles go straight into it.
- Several versions of one movie are kept side by side, for example
  `Example Movie (1999) - 1080p.mkv` and `Example Movie (1999) - 2160p.mkv`.
- Two-part movies become `-part1` and `-part2`, which Jellyfin plays as one.
- Source folders that end up empty are removed. Leftover text files and samples
  stay, along with their folder.

## How it decides

**Shows** are recognized by numbering such as `S01E02`, `1x02`, a season folder,
or an air date. JMO looks the show up on TVMaze to get its year and episode
titles. If it can't find the show or can't tell which one it is, it uses the
name and numbering from the files. For anime-style numbering without a season it
needs the lookup, so an unknown show stays where it is. TVMaze numbers the
seasons of a few long-running shows by year, and Jellyfin's own sources may not;
the preview marks those episodes.

**Movies** are recognized by a year or release tags in the file or folder name.
They aren't looked up online. A movie without a year is still sorted, with a
note, because Jellyfin may pick the wrong one.

Everything else stays where it is, with a reason. Add `--full` to list every
file. The usual fix is to rename the folder, for example to `Title (1999)`, and
run the command again.

If there are two copies of the same episode or version, the better one is moved
and the other is left where it is. A file that is already organized is never
replaced.

A file that is already organized keeps its episode number and title. If its show
folder is renamed, it goes along. Folder names written by older versions, such as
`Example~003A The Show`, are cleaned up to `Example - The Show`. The same goes for
such codes in episode names.

**Other numbering.** Some files hold two short episodes that the TV database counts
separately. When the number doesn't fit but the title clearly does, JMO uses the
database's number and marks it as `numbered by its title`. When a name gives only
the season, as in `Show.S02.1080p.mkv`, JMO reads the title stored inside the
`.mkv` file.

**Half episodes**, such as `S01E03b`, stay in place, because Jellyfin has no
number for them.

## Torrents

Files that belong to a torrent in qBittorrent stay where they are, so moving
them doesn't stop the torrent. JMO reads qBittorrent's own list of torrents and
never changes it. Remove a torrent from qBittorrent and run `jmo organize` again
to sort its files. For another torrent program, use `--skip`.

## Undo

```text
jmo undo
```

This puts back everything the last run moved. Run it again to undo the run
before that. If a run is interrupted, run the same `organize` command again to
carry on, or use `jmo undo` to go back.

## What it won't do

- Delete or overwrite a video, subtitle, or picture.
- Move files between drives. Use a `--to` folder on the same drive.
- Work on a network share that can't guarantee a move won't overwrite a file.
  Run JMO on the machine that holds the files instead.
- Unpack RAR archives. A video that is still packed is listed, so you can
  extract it and run the command again.
- Sort DVD or Blu-ray folders (`VIDEO_TS`, `BDMV`) or disc images.

Lookups and undo records are kept in `%LOCALAPPDATA%\JMO` on Windows,
`~/Library/Application Support/jmo` on macOS, and `~/.local/state/jmo` on Linux.
Set `JMO_STATE_DIR` to change that. Deleting this folder removes the ability to
undo earlier runs.
