import os
import sqlite3
from datetime import date, timedelta

import aiohttp
import discord
from discord import app_commands
from discord.ext import tasks
from dotenv import load_dotenv

# ---------- 1. Configuration ----------

load_dotenv()
token = os.environ["DISCORD_TOKEN"]
tmdb_token = os.environ["TMDB_TOKEN"]
salon_trailers = int(os.environ["SALON_TRAILERS"])

# Les listes TMDB à surveiller : (chemin, type de titre)
LISTES = [
    ("movie/upcoming", "movie"),      # films bientôt au cinéma
    ("movie/now_playing", "movie"),   # films à l'affiche
    ("trending/tv/week", "tv"),       # séries populaires cette semaine
]

# La base qui retient ce qui a déjà été vu ou posté
base = sqlite3.connect("trailers.db")
base.execute("CREATE TABLE IF NOT EXISTS videos_vues (id TEXT PRIMARY KEY)")
base.execute("CREATE TABLE IF NOT EXISTS titres_postes (id TEXT PRIMARY KEY, jour TEXT)")

bot = discord.Client(intents=discord.Intents.default())
tree = app_commands.CommandTree(bot)


# ---------- 2. Demandes à TMDB ----------

# Envoie une demande à TMDB et renvoie la réponse sous forme de dictionnaire
async def appeler_tmdb(chemin, params):
    async with aiohttp.ClientSession() as session:
        async with session.get(
            f"https://api.themoviedb.org/3/{chemin}",
            params=params,
            headers={"Authorization": f"Bearer {tmdb_token}"},
        ) as reponse:
            return await reponse.json()


# Cherche les films et les séries, et renvoie les 5 premiers
async def chercher_films(titre):
    donnees = await appeler_tmdb("search/multi", {"query": titre, "language": "fr-FR"})

    resultats = []
    for r in donnees["results"]:
        if r["media_type"] == "movie":
            r["type"] = "🎬 Film"
            resultats.append(r)
        elif r["media_type"] == "tv":
            # On donne aux séries les mêmes noms de champs qu'aux films
            r["type"] = "📺 Série"
            r["title"] = r["name"]
            r["release_date"] = r.get("first_air_date")
            resultats.append(r)

    return resultats[:5]


# Récupère la fiche complète d'un film ou d'une série, avec casting et vidéos
async def charger_details(film):
    type_titre = film["media_type"]
    langue = film.get("original_language", "en")
    return await appeler_tmdb(f"{type_titre}/{film['id']}", {
        "language": "fr-FR",
        "append_to_response": "credits,videos",
        "include_video_language": f"{langue},en",
    })


# Choisit le trailer en VO le plus récent (officiel de préférence).
# Renvoie son identifiant YouTube, ou None
def trouver_trailer(details):
    langue = details.get("original_language")
    trailers = []
    for video in details["videos"]["results"]:
        if video["type"] == "Trailer" and video["site"] == "YouTube":
            trailers.append(video)
    if not trailers:
        return None

    trailers.sort(
        key=lambda v: (v["iso_639_1"] == langue, v["official"], v["published_at"]),
        reverse=True,
    )
    return trailers[0]["key"]


# L'image d'aperçu du trailer : la grande version si YouTube l'a, sinon la moyenne
async def image_trailer(cle):
    grande = f"https://img.youtube.com/vi/{cle}/maxresdefault.jpg"
    async with aiohttp.ClientSession() as session:
        async with session.head(grande) as reponse:
            if reponse.status == 200:
                return grande
    return f"https://img.youtube.com/vi/{cle}/hqdefault.jpg"


# ---------- 3. Affichage ----------

# Fabrique la fiche d'un film ou d'une série : la carte, le bouton trailer et le menu
async def creer_fiche(film, films):
    details = await charger_details(film)
    equipe = details.get("credits", {})

    # Première ligne : type, date de sortie, note
    sortie = film.get("release_date")
    sortie = date.fromisoformat(sortie).strftime("%d/%m/%Y") if sortie else "date inconnue"
    lignes = [f"{film['type']} · 📅 {sortie} · ⭐ {film.get('vote_average', 0):.1f}/10"]

    # Deuxième ligne : durée et genres
    infos = []
    if details.get("runtime"):
        heures, minutes = divmod(details["runtime"], 60)
        infos.append(f"⏱️ {heures} h {minutes:02d}")
    elif details.get("episode_run_time"):
        infos.append(f"⏱️ {details['episode_run_time'][0]} min / épisode")
    genres = [g["name"] for g in details.get("genres", [])][:2]
    if genres:
        infos.append(f"🎭 {', '.join(genres)}")
    if infos:
        lignes.append(" · ".join(infos))

    # Réalisateur pour un film, créateur pour une série
    if film["media_type"] == "movie":
        noms = [p["name"] for p in equipe.get("crew", []) if p["job"] == "Director"][:2]
    else:
        noms = [p["name"] for p in details.get("created_by", [])][:2]
    if noms:
        lignes.append(f"🎥 {', '.join(noms)}")

    acteurs = [p["name"] for p in equipe.get("cast", [])][:3]
    if acteurs:
        lignes.append(f"👥 {', '.join(acteurs)}")

    # Le haut de la carte : titre et résumé, avec l'affiche à droite
    haut = f"## {film['title']}\n{film.get('overview') or 'Pas de résumé disponible.'}"
    if film.get("poster_path"):
        affiche = discord.ui.Thumbnail(f"https://image.tmdb.org/t/p/w342{film['poster_path']}")
        carte = discord.ui.Container(discord.ui.Section(haut, accessory=affiche))
    else:
        carte = discord.ui.Container(discord.ui.TextDisplay(haut))
    carte.accent_colour = discord.Color.gold()
    carte.add_item(discord.ui.TextDisplay("\n".join(lignes)))

    # En bas : l'aperçu du trailer et son bouton, sinon l'image du film
    cle = trouver_trailer(details)
    if cle:
        image = await image_trailer(cle)
        carte.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem(image)))
        carte.add_item(discord.ui.ActionRow(BoutonTrailer(cle)))
    elif film.get("backdrop_path"):
        image = f"https://image.tmdb.org/t/p/w780{film['backdrop_path']}"
        carte.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem(image)))

    carte.add_item(discord.ui.ActionRow(MenuFilms(films)))

    fiche = discord.ui.LayoutView(timeout=None)
    fiche.add_item(carte)
    return fiche


# Le bouton qui ouvre le trailer sur YouTube
class BoutonTrailer(discord.ui.Button):
    def __init__(self, cle):
        super().__init__(label="Voir le trailer", emoji="▶️", url=f"https://www.youtube.com/watch?v={cle}")


# Le menu déroulant en bas de la carte
class MenuFilms(discord.ui.Select):
    def __init__(self, films):
        options = []
        for i, film in enumerate(films):
            annee = (film.get("release_date") or "?")[:4]
            nom = f"{film['type'][0]} {film['title']} ({annee})"
            options.append(discord.SelectOption(label=nom[:100], value=str(i)))

        super().__init__(placeholder="Pas le bon titre ?", options=options)
        self.films = films

    # Appelée quand quelqu'un choisit une ligne du menu
    async def callback(self, interaction: discord.Interaction):
        film = self.films[int(self.values[0])]
        await interaction.response.edit_message(view=await creer_fiche(film, self.films))


# Déduit le rythme à partir des dates des épisodes
def trouver_rythme(episodes):
    dates = []
    for episode in episodes:
        if episode.get("air_date"):
            dates.append(episode["air_date"])

    if len(dates) < 2:
        return "Inconnu"

    jours = sorted(set(dates))
    if len(jours) == 1:
        return "Tout d'un coup"

    ecarts = []
    for i in range(1, len(jours)):
        ecart = date.fromisoformat(jours[i]) - date.fromisoformat(jours[i - 1])
        ecarts.append(ecart.days)

    if ecarts.count(7) > len(ecarts) / 2:
        return "Chaque semaine"
    return "Irrégulier"


# ---------- 4. Trailers automatiques ----------

# Renvoie les trailers en VO récents et jamais vus d'un film ou d'une série
async def nouveaux_trailers(type_titre, titre):
    langue = titre["original_language"]
    donnees = await appeler_tmdb(
        f"{type_titre}/{titre['id']}/videos", {"include_video_language": langue}
    )
    limite = (date.today() - timedelta(days=7)).isoformat()

    trailers = []
    for video in donnees.get("results", []):
        if video["type"] != "Trailer" or video["site"] != "YouTube":
            continue
        if video["iso_639_1"] != langue:
            continue
        if video["published_at"][:10] < limite:
            continue
        if base.execute("SELECT 1 FROM videos_vues WHERE id = ?", (video["key"],)).fetchone():
            continue
        trailers.append(video)
    return trailers


# Fabrique le message : titre et résumé en français, puis le lien du trailer
def creer_message(titre, video):
    nom = titre.get("title") or titre.get("name")
    texte = f"🎬 **{nom}**"
    if titre.get("release_date"):
        texte += f" · au cinéma le {date.fromisoformat(titre['release_date']):%d/%m/%Y}"
    if titre.get("overview"):
        texte += f"\n> {titre['overview']}"
    return f"{texte}\nhttps://www.youtube.com/watch?v={video['key']}"


# Toutes les 30 minutes : poste les nouveaux trailers
@tasks.loop(minutes=30)
async def verifier_trailers():
    salon = bot.get_channel(salon_trailers)

    # Base vide = premier lancement : on note tout sans rien poster
    premier_tour = base.execute("SELECT COUNT(*) FROM videos_vues").fetchone()[0] == 0

    for chemin, type_titre in LISTES:
        try:
            liste = await appeler_tmdb(chemin, {"language": "fr-FR", "region": "FR"})
        except Exception as erreur:
            print(f"Liste {chemin} illisible : {erreur}")
            continue

        for titre in liste.get("results", []):
            try:
                trailers = await nouveaux_trailers(type_titre, titre)
                if not trailers:
                    continue

                # On note toutes ces vidéos comme vues, même celles qu'on ne poste pas
                for video in trailers:
                    base.execute("INSERT OR IGNORE INTO videos_vues (id) VALUES (?)", (video["key"],))
                base.commit()

                # Un seul trailer par titre tous les 2 jours (évite le même trailer posté par deux studios)
                cle = f"{type_titre}-{titre['id']}"
                ligne = base.execute("SELECT jour FROM titres_postes WHERE id = ?", (cle,)).fetchone()
                if ligne and date.today() - date.fromisoformat(ligne[0]) < timedelta(days=2):
                    continue

                # On prend le plus récent, en préférant les officiels
                trailers.sort(key=lambda v: (v["official"], v["published_at"]), reverse=True)
                choisi = trailers[0]

                if not premier_tour:
                    await salon.send(creer_message(titre, choisi))
                base.execute(
                    "INSERT OR REPLACE INTO titres_postes (id, jour) VALUES (?, ?)",
                    (cle, date.today().isoformat()),
                )
                base.commit()
            except Exception as erreur:
                print(f"Erreur sur {titre.get('title') or titre.get('name')} : {erreur}")


# Attend que le bot soit connecté avant le premier tour
@verifier_trailers.before_loop
async def avant_verification():
    await bot.wait_until_ready()


# ---------- 5. Commandes ----------

@tree.command(name="ping", description="Teste si le bot répond")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message("Pong !")


@tree.command(name="info", description="Donne la fiche d'un film ou d'une série")
async def info(interaction: discord.Interaction, titre: str):
    films = await chercher_films(titre)

    if not films:
        await interaction.response.send_message(f"Aucun résultat pour « {titre} ».")
        return

    await interaction.response.send_message(view=await creer_fiche(films[0], films))


@tree.command(name="serie", description="Donne les épisodes d'une série")
async def serie(interaction: discord.Interaction, titre: str):
    # Première demande : trouver le numéro (id) de la série
    recherche = await appeler_tmdb("search/tv", {"query": titre, "language": "fr-FR"})

    if not recherche["results"]:
        await interaction.response.send_message(f"Aucune série pour « {titre} ».")
        return

    # Deuxième demande : récupérer sa fiche complète
    id_serie = recherche["results"][0]["id"]
    fiche = await appeler_tmdb(f"tv/{id_serie}", {"language": "fr-FR"})

    carte = discord.Embed(
        title=fiche["name"],
        description=fiche.get("overview") or "Pas de résumé disponible.",
        color=discord.Color.gold(),
    )
    carte.add_field(name="Saisons", value=fiche["number_of_seasons"])
    carte.add_field(name="Épisodes", value=fiche["number_of_episodes"])

    # Seulement si un épisode est prévu
    prochain = fiche.get("next_episode_to_air")
    if prochain:
        numero = prochain["season_number"]
        texte = f"S{numero}E{prochain['episode_number']} le {prochain['air_date']}"
        carte.add_field(name="Prochain épisode", value=texte)

        # Troisième demande : les épisodes de cette saison
        saison = await appeler_tmdb(f"tv/{id_serie}/season/{numero}", {"language": "fr-FR"})
        carte.add_field(name="Rythme", value=trouver_rythme(saison["episodes"]))

    if fiche.get("poster_path"):
        carte.set_thumbnail(url=f"https://image.tmdb.org/t/p/w342{fiche['poster_path']}")

    await interaction.response.send_message(embed=carte)


# ---------- 6. Démarrage ----------

# Envoie la liste des commandes à Discord
@bot.event
async def setup_hook():
    await tree.sync()
    verifier_trailers.start()


@bot.event
async def on_ready():
    print(f"Connecté en tant que {bot.user}")


bot.run(token)