import os
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone

import aiohttp
import discord
from discord import app_commands
from discord.ext import tasks
from dotenv import load_dotenv

# ---------- 1. Configuration ----------

load_dotenv()
token = os.environ["DISCORD_TOKEN"]
tmdb_token = os.environ["TMDB_TOKEN"]
igdb_client_id = os.environ["IGDB_CLIENT_ID"]
igdb_client_secret = os.environ["IGDB_CLIENT_SECRET"]
salon_trailers = int(os.environ["SALON_TRAILERS"])

# Les listes TMDB à surveiller : (chemin, type de titre)
LISTES = [
    ("movie/upcoming", "movie"),      # films bientôt au cinéma
    ("movie/now_playing", "movie"),   # films à l'affiche
    ("trending/tv/week", "tv"),       # séries populaires cette semaine
]

# Les types de jeux IGDB qu'on garde : jeu principal, extension autonome,
# remake, remaster, édition enrichie (on écarte les DLC, packs, mods...)
TYPES_JEU = "(0,4,8,9,10)"

# La base qui retient ce qui a déjà été vu ou posté
base = sqlite3.connect("trailers.db")
base.execute("CREATE TABLE IF NOT EXISTS videos_vues (id TEXT PRIMARY KEY)")
base.execute("CREATE TABLE IF NOT EXISTS titres_postes (id TEXT PRIMARY KEY, jour TEXT)")
base.execute("CREATE TABLE IF NOT EXISTS jeux_suivis (id TEXT PRIMARY KEY)")

bot = discord.Client(intents=discord.Intents.default())
tree = app_commands.CommandTree(bot)


# ---------- 2. Demandes à TMDB (films et séries) ----------

# Envoie une demande à TMDB et renvoie la réponse sous forme de dictionnaire
async def appeler_tmdb(chemin, params):
    async with aiohttp.ClientSession() as session:
        async with session.get(
            f"https://api.themoviedb.org/3/{chemin}",
            params=params,
            headers={"Authorization": f"Bearer {tmdb_token}"},
        ) as reponse:
            return await reponse.json()


# Cherche des films ("movie") ou des séries ("tv"), et renvoie les 5 premiers
async def chercher_tmdb(type_titre, titre):
    donnees = await appeler_tmdb(f"search/{type_titre}", {"query": titre, "language": "fr-FR"})

    resultats = []
    for r in donnees["results"][:5]:
        r["media_type"] = type_titre
        if type_titre == "movie":
            r["type"] = "🎬 Film"
        else:
            # On donne aux séries les mêmes noms de champs qu'aux films
            r["type"] = "📺 Série"
            r["title"] = r["name"]
            r["release_date"] = r.get("first_air_date")
        resultats.append(r)
    return resultats


# Récupère la fiche complète d'un film ou d'une série, avec casting et vidéos
async def charger_details(film):
    langue = film.get("original_language", "en")
    return await appeler_tmdb(f"{film['media_type']}/{film['id']}", {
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


# ---------- 3. Demandes à IGDB (jeux) ----------

# Le jeton d'accès IGDB, gardé en mémoire jusqu'à son expiration
jeton_igdb = {"valeur": None, "expire": 0}


# Renvoie un jeton valide, en demandant un nouveau à Twitch si besoin
async def obtenir_jeton_igdb():
    if time.time() < jeton_igdb["expire"]:
        return jeton_igdb["valeur"]

    async with aiohttp.ClientSession() as session:
        async with session.post("https://id.twitch.tv/oauth2/token", params={
            "client_id": igdb_client_id,
            "client_secret": igdb_client_secret,
            "grant_type": "client_credentials",
        }) as reponse:
            donnees = await reponse.json()

    jeton_igdb["valeur"] = donnees["access_token"]
    # On le renouvelle une heure avant son expiration, par sécurité
    jeton_igdb["expire"] = time.time() + donnees["expires_in"] - 3600
    return jeton_igdb["valeur"]


# Envoie une requête à IGDB et renvoie la liste des résultats
async def appeler_igdb(chemin, requete):
    jeton = await obtenir_jeton_igdb()
    async with aiohttp.ClientSession() as session:
        async with session.post(
            f"https://api.igdb.com/v4/{chemin}",
            data=requete,
            headers={"Client-ID": igdb_client_id, "Authorization": f"Bearer {jeton}"},
        ) as reponse:
            return await reponse.json()


# Les informations qu'on demande pour chaque jeu
CHAMPS_JEU = (
    "name, summary, first_release_date, total_rating, total_rating_count, hypes, "
    "cover.image_id, screenshots.image_id, genres.name, platforms.abbreviation, "
    "involved_companies.company.name, involved_companies.developer, "
    "videos.name, videos.video_id"
)


# Transforme une date IGDB (nombre de secondes depuis 1970) en "AAAA-MM-JJ"
def date_igdb(secondes):
    if not secondes:
        return None
    return datetime.fromtimestamp(secondes, timezone.utc).date().isoformat()


# Cherche des jeux et renvoie les 5 plus connus
async def chercher_jeux(titre):
    titre = titre.replace('"', "")
    jeux = await appeler_igdb(
        "games", f'search "{titre}"; fields {CHAMPS_JEU}; where game_type = {TYPES_JEU}; limit 30;'
    )

    # La recherche IGDB ne trie pas par popularité : on le fait nous-mêmes
    jeux.sort(key=lambda j: j.get("total_rating_count", 0) + j.get("hypes", 0), reverse=True)

    for jeu in jeux:
        jeu["title"] = jeu["name"]
        jeu["type"] = "🎮 Jeu"
        jeu["release_date"] = date_igdb(jeu.get("first_release_date"))
    return jeux[:5]


# Renvoie l'identifiant YouTube du trailer le plus récent d'un jeu, ou None
def trailer_jeu(jeu):
    trailers = []
    for video in jeu.get("videos", []):
        if "trailer" in video.get("name", "").lower():
            trailers.append(video)
    if not trailers:
        return None
    # Chez IGDB, une vidéo ajoutée plus tard a un numéro (id) plus grand
    return max(trailers, key=lambda v: v["id"])["video_id"]


# ---------- 4. Affichage ----------

# Écrit une date "AAAA-MM-JJ" en "JJ/MM/AAAA"
def date_fr(texte):
    if not texte:
        return "date inconnue"
    return date.fromisoformat(texte).strftime("%d/%m/%Y")


# L'image d'aperçu du trailer : la grande version si YouTube l'a, sinon la moyenne
async def image_trailer(cle):
    grande = f"https://img.youtube.com/vi/{cle}/maxresdefault.jpg"
    async with aiohttp.ClientSession() as session:
        async with session.head(grande) as reponse:
            if reponse.status == 200:
                return grande
    return f"https://img.youtube.com/vi/{cle}/hqdefault.jpg"


# Assemble une fiche, la même pour un film, une série ou un jeu :
# titre et résumé avec l'affiche à droite, les infos, puis le trailer
# (ou une image si pas de trailer), et enfin le menu "Pas le bon titre ?"
async def assembler_fiche(titre, resume, affiche, lignes, image, cle_trailer, menu):
    haut = f"## {titre}\n{resume}"
    if affiche:
        carte = discord.ui.Container(discord.ui.Section(haut, accessory=discord.ui.Thumbnail(affiche)))
    else:
        carte = discord.ui.Container(discord.ui.TextDisplay(haut))
    carte.accent_colour = discord.Color.gold()
    carte.add_item(discord.ui.TextDisplay("\n".join(lignes)))

    if cle_trailer:
        image = await image_trailer(cle_trailer)
    if image:
        carte.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem(image)))
    if cle_trailer:
        carte.add_item(discord.ui.ActionRow(BoutonTrailer(cle_trailer)))

    carte.add_item(discord.ui.ActionRow(menu))

    fiche = discord.ui.LayoutView(timeout=None)
    fiche.add_item(carte)
    return fiche


# La fiche d'un film ou d'une série
async def fiche_tmdb(film, films):
    details = await charger_details(film)
    equipe = details.get("credits", {})

    # Type, date de sortie, note
    lignes = [f"{film['type']} · 📅 {date_fr(film.get('release_date'))} · ⭐ {film.get('vote_average', 0):.1f}/10"]

    # Durée et genres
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

    # Pour une série : saisons, épisodes, et le prochain épisode s'il est prévu
    if film["media_type"] == "tv":
        saisons = details.get("number_of_seasons", 0)
        episodes = details.get("number_of_episodes", 0)
        lignes.append(f"📺 {saisons} saison{'s' if saisons > 1 else ''} · {episodes} épisodes")

        prochain = details.get("next_episode_to_air")
        if prochain:
            numero = prochain["season_number"]
            saison = await appeler_tmdb(f"tv/{film['id']}/season/{numero}", {"language": "fr-FR"})
            lignes.append(
                f"⏭️ S{numero}E{prochain['episode_number']} le {date_fr(prochain['air_date'])}"
                f" · 🔁 {trouver_rythme(saison['episodes'])}"
            )

    affiche = None
    if film.get("poster_path"):
        affiche = f"https://image.tmdb.org/t/p/w342{film['poster_path']}"
    image = None
    if film.get("backdrop_path"):
        image = f"https://image.tmdb.org/t/p/w780{film['backdrop_path']}"

    return await assembler_fiche(
        film["title"],
        film.get("overview") or "Pas de résumé disponible.",
        affiche,
        lignes,
        image,
        trouver_trailer(details),
        MenuChoix(films, fiche_tmdb),
    )


# La fiche d'un jeu
async def fiche_jeu(jeu, jeux):
    ligne = f"🎮 Jeu · 📅 {date_fr(jeu.get('release_date'))}"
    if jeu.get("total_rating"):
        ligne += f" · ⭐ {jeu['total_rating'] / 10:.1f}/10"
    lignes = [ligne]

    # Plateformes et genres
    infos = []
    plateformes = [p["abbreviation"] for p in jeu.get("platforms", []) if p.get("abbreviation")][:4]
    if plateformes:
        infos.append(f"🕹️ {', '.join(plateformes)}")
    genres = [g["name"] for g in jeu.get("genres", [])][:2]
    if genres:
        infos.append(f"🎭 {', '.join(genres)}")
    if infos:
        lignes.append(" · ".join(infos))

    studios = [c["company"]["name"] for c in jeu.get("involved_companies", []) if c.get("developer")][:2]
    if studios:
        lignes.append(f"🏢 {', '.join(studios)}")

    # Le résumé IGDB n'existe qu'en anglais, et peut être long : on le coupe
    resume = jeu.get("summary") or "Pas de résumé disponible."
    if len(resume) > 500:
        resume = resume[:500].rsplit(" ", 1)[0] + "…"

    affiche = None
    if jeu.get("cover"):
        affiche = f"https://images.igdb.com/igdb/image/upload/t_cover_big/{jeu['cover']['image_id']}.jpg"
    image = None
    if jeu.get("screenshots"):
        image = f"https://images.igdb.com/igdb/image/upload/t_screenshot_big/{jeu['screenshots'][0]['image_id']}.jpg"

    return await assembler_fiche(
        jeu["title"], resume, affiche, lignes, image, trailer_jeu(jeu), MenuChoix(jeux, fiche_jeu)
    )


# Le bouton qui ouvre le trailer sur YouTube
class BoutonTrailer(discord.ui.Button):
    def __init__(self, cle):
        super().__init__(label="Voir le trailer", emoji="▶️", url=f"https://www.youtube.com/watch?v={cle}")


# Le menu "Pas le bon titre ?" en bas de la fiche.
# "fabrique" est la fonction qui crée la fiche (fiche_tmdb ou fiche_jeu)
class MenuChoix(discord.ui.Select):
    def __init__(self, resultats, fabrique):
        options = []
        for i, r in enumerate(resultats):
            annee = (r.get("release_date") or "?")[:4]
            nom = f"{r['type'][0]} {r['title']} ({annee})"
            options.append(discord.SelectOption(label=nom[:100], value=str(i)))

        super().__init__(placeholder="Pas le bon titre ?", options=options)
        self.resultats = resultats
        self.fabrique = fabrique

    # Appelée quand quelqu'un choisit une ligne du menu
    async def callback(self, interaction: discord.Interaction):
        # On prévient Discord qu'on travaille, la fiche peut prendre quelques secondes
        await interaction.response.defer()
        choix = self.resultats[int(self.values[0])]
        fiche = await self.fabrique(choix, self.resultats)
        await interaction.edit_original_response(view=fiche)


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


# ---------- 5. Trailers automatiques ----------

# Vrai si ce titre a déjà eu un trailer posté il y a moins de 2 jours
# (évite le même trailer posté par deux studios, ou en plusieurs versions)
def poste_recemment(cle):
    ligne = base.execute("SELECT jour FROM titres_postes WHERE id = ?", (cle,)).fetchone()
    return ligne and date.today() - date.fromisoformat(ligne[0]) < timedelta(days=2)


def noter_poste(cle):
    base.execute(
        "INSERT OR REPLACE INTO titres_postes (id, jour) VALUES (?, ?)",
        (cle, date.today().isoformat()),
    )
    base.commit()


def deja_vue(id_video):
    return base.execute("SELECT 1 FROM videos_vues WHERE id = ?", (id_video,)).fetchone()


def noter_vues(ids_videos):
    for id_video in ids_videos:
        base.execute("INSERT OR IGNORE INTO videos_vues (id) VALUES (?)", (id_video,))
    base.commit()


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
        if deja_vue(video["key"]):
            continue
        trailers.append(video)
    return trailers


# Le message d'un film ou d'une série : titre et résumé en français, puis le lien
def message_tmdb(titre, video):
    nom = titre.get("title") or titre.get("name")
    texte = f"🎬 **{nom}**"
    if titre.get("release_date"):
        texte += f" · au cinéma le {date_fr(titre['release_date'])}"
    if titre.get("overview"):
        texte += f"\n> {titre['overview']}"
    return f"{texte}\nhttps://www.youtube.com/watch?v={video['key']}"


# Le message d'un jeu : titre, date de sortie, début du résumé, puis le lien
def message_jeu(jeu, id_video):
    texte = f"🎮 **{jeu['name']}**"
    if jeu.get("first_release_date"):
        texte += f" · sortie le {date_fr(date_igdb(jeu['first_release_date']))}"
    if jeu.get("summary"):
        resume = jeu["summary"]
        if len(resume) > 300:
            resume = resume[:300].rsplit(" ", 1)[0] + "…"
        texte += f"\n> {resume}"
    return f"{texte}\nhttps://www.youtube.com/watch?v={id_video}"


# Les films et les séries
async def verifier_films(salon):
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
                noter_vues([v["key"] for v in trailers])

                cle = f"{type_titre}-{titre['id']}"
                if poste_recemment(cle):
                    continue

                # On prend le plus récent, en préférant les officiels
                trailers.sort(key=lambda v: (v["official"], v["published_at"]), reverse=True)
                if not premier_tour:
                    await salon.send(message_tmdb(titre, trailers[0]))
                noter_poste(cle)
            except Exception as erreur:
                print(f"Erreur sur {titre.get('title') or titre.get('name')} : {erreur}")


# Les jeux attendus : sortis il y a moins d'un mois ou prévus dans les 6 mois
async def verifier_jeux(salon):
    maintenant = int(time.time())
    jeux = await appeler_igdb("games", (
        "fields name, summary, first_release_date, videos.name, videos.video_id; "
        f"where first_release_date > {maintenant - 30 * 86400} "
        f"& first_release_date < {maintenant + 180 * 86400} "
        f"& game_type = {TYPES_JEU} & hypes > 5; "
        "sort hypes desc; limit 50;"
    ))

    for jeu in jeux:
        try:
            trailers = []
            for video in jeu.get("videos", []):
                if "trailer" in video.get("name", "").lower() and not deja_vue(video["video_id"]):
                    trailers.append(video)
            noter_vues([v["video_id"] for v in trailers])

            # IGDB ne date pas ses vidéos. Quand un jeu entre dans la liste,
            # on note ses trailers sans les poster : seuls les suivants le seront
            cle = f"game-{jeu['id']}"
            if not base.execute("SELECT 1 FROM jeux_suivis WHERE id = ?", (cle,)).fetchone():
                base.execute("INSERT INTO jeux_suivis (id) VALUES (?)", (cle,))
                base.commit()
                continue

            if not trailers or poste_recemment(cle):
                continue

            # Le plus récent : celui avec le plus grand numéro (id)
            choisi = max(trailers, key=lambda v: v["id"])
            await salon.send(message_jeu(jeu, choisi["video_id"]))
            noter_poste(cle)
        except Exception as erreur:
            print(f"Erreur sur {jeu.get('name')} : {erreur}")


# Toutes les 30 minutes : poste les nouveaux trailers
@tasks.loop(minutes=30)
async def verifier_trailers():
    salon = bot.get_channel(salon_trailers)
    try:
        await verifier_films(salon)
    except Exception as erreur:
        print(f"Erreur films : {erreur}")
    try:
        await verifier_jeux(salon)
    except Exception as erreur:
        print(f"Erreur jeux : {erreur}")


# Attend que le bot soit connecté avant le premier tour
@verifier_trailers.before_loop
async def avant_verification():
    await bot.wait_until_ready()


# ---------- 6. Commandes ----------

# Répond avec la fiche du premier résultat, ou un message s'il n'y en a pas
async def repondre(interaction, resultats, fabrique, titre):
    if not resultats:
        await interaction.followup.send(f"Aucun résultat pour « {titre} ».")
        return
    await interaction.followup.send(view=await fabrique(resultats[0], resultats))


@tree.command(name="ping", description="Teste si le bot répond")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message("Pong !")


@tree.command(name="film", description="Donne la fiche d'un film")
async def film(interaction: discord.Interaction, titre: str):
    await interaction.response.defer()
    await repondre(interaction, await chercher_tmdb("movie", titre), fiche_tmdb, titre)


@tree.command(name="serie", description="Donne la fiche d'une série et ses prochains épisodes")
async def serie(interaction: discord.Interaction, titre: str):
    await interaction.response.defer()
    await repondre(interaction, await chercher_tmdb("tv", titre), fiche_tmdb, titre)


@tree.command(name="jeu", description="Donne la fiche d'un jeu vidéo")
async def jeu(interaction: discord.Interaction, titre: str):
    await interaction.response.defer()
    await repondre(interaction, await chercher_jeux(titre), fiche_jeu, titre)


# ---------- 7. Démarrage ----------

# Envoie la liste des commandes à Discord
@bot.event
async def setup_hook():
    await tree.sync()
    verifier_trailers.start()


@bot.event
async def on_ready():
    print(f"Connecté en tant que {bot.user}")


bot.run(token)
