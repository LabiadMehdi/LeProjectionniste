# Trailer Bot

Bot Discord qui poste les nouveaux trailers et donne les infos de sortie
des films, séries et jeux.

## V1 : films et séries
- [x] Le bot se connecte et répond à `/ping`
- [x] Poste automatiquement les nouveaux trailers dans un salon dédié
  (VO, avec titre et résumé en français)
- [x] `/info <titre>` : fiche d'un film ou d'une série (sortie, durée,
  genres, réalisation, casting, trailer)
- [x] `/serie <titre>` : nombre d'épisodes, rythme, prochain épisode

## V2 : jeux
- [ ] Trailers de jeux
- [ ] `/info` pour les jeux

## Plus tard
- [ ] `/trailer <titre>`
- [ ] `/prochainement`
- [ ] `/suivre <titre>` et rappels le jour de la sortie
- [ ] Réglages admin : salon, catégories, rôles à mentionner

## Technique
Python, discord.py, SQLite, API TMDB (films, séries et leurs trailers),
IGDB (jeux)