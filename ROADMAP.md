# Roadmap

## Choose the games to track

The trainer only runs while a tracked game runs, and the tracked games are fixed in the code
(`TRACKED_GAMES` in `minimap_trainer.py`): only `League of Legends.exe` for now.

Add a dropdown in the trainer settings to choose them:

- one checkbox per game program (`.exe`), with "Select all" and "Select none" entries;
- a way to add a program that is not listed yet;
- the selection saved in `settings.json`, like the other settings.
