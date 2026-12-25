# Trailer Bot

Bot Discord qui poste les nouveaux trailers et donne les infos de sortie
des films, séries et jeux.

## V1 : films et séries
- [x] Le bot se connecte et répond à `/ping`
- [x] Poste automatiquement les nouveaux trailers dans un salon dédié
  (VO, avec titre et résumé en français)
- [x] `/film <titre>` : fiche d'un film (sortie, durée, genres,
  réalisation, casting, trailer)
- [x] `/serie <titre>` : fiche d'une série, avec saisons, épisodes,
  prochain épisode et rythme

## V2 : jeux
- [x] Trailers de jeux (jeux attendus des 6 prochains mois)
- [x] `/jeu <titre>` : fiche d'un jeu (sortie, plateformes, studio,
  genres, note, trailer ; résumé en anglais)

## Plus tard
- [x] `/prochainement` : sorties des 30 prochains jours (cinéma en France,
  nouvelles saisons, jeux), et récap posté chaque lundi à 9 h
- [x] Bouton 🔔 Suivre sur les fiches : mention dans le salon le jour de la
  sortie (films, jeux) ou de chaque nouvelle saison (séries) ; `/suivis`
  pour voir et retirer ses titres
- [x] Bouton 🔍 Similaires sur les fiches (recommandations TMDB / IGDB)
- [x] Réactions 🔥 / 😴 sous chaque trailer posté

## Technique
Python, discord.py, SQLite, API TMDB (films, séries et leurs trailers),
IGDB (jeux)

Installation sur un serveur : voir `DEPLOIEMENT.md`.
