import asyncio
import os
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from datetime import time as heure
from zoneinfo import ZoneInfo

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
# Qui suit quoi : cle = "movie-123", "tv-456" ou "game-789"
base.execute(
    "CREATE TABLE IF NOT EXISTS suivis (utilisateur INTEGER, cle TEXT, nom TEXT,"
    " PRIMARY KEY (utilisateur, cle))"
)
# Les rappels déjà envoyés : quoi = la date de sortie, ou la saison ("S3")
base.execute("CREATE TABLE IF NOT EXISTS rappels_envoyes (cle TEXT, quoi TEXT, PRIMARY KEY (cle, quoi))")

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

    return [normaliser_tmdb(r, type_titre) for r in donnees["results"][:5]]


# Ajoute à un film ou une série les champs communs : type, titre, date
def normaliser_tmdb(r, type_titre):
    r["media_type"] = type_titre
    if type_titre == "movie":
        r["type"] = "🎬 Film"
    else:
        # On donne aux séries les mêmes noms de champs qu'aux films
        r["type"] = "📺 Série"
        r["title"] = r["name"]
        r["release_date"] = r.get("first_air_date")
    return r


# Récupère la fiche complète d'un film ou d'une série, avec casting et vidéos
async def charger_details(film):
    langue = film.get("original_language", "en")
    return await appeler_tmdb(f"{film['media_type']}/{film['id']}", {
        "language": "fr-FR",
        "append_to_response": "credits,videos,release_dates",
        "include_video_language": f"{langue},en",
    })


# La date de sortie d'un film en France : au cinéma de préférence, sinon
# en sortie limitée, sinon en ligne, et à défaut la date mondiale
def date_sortie_film(details):
    dates_fr = {}
    for pays in details.get("release_dates", {}).get("results", []):
        if pays["iso_3166_1"] == "FR":
            for sortie in pays["release_dates"]:
                # type 3 = cinéma, 2 = sortie limitée, 4 = en ligne
                dates_fr.setdefault(sortie["type"], sortie["release_date"][:10])
    for type_sortie in (3, 2, 4):
        if type_sortie in dates_fr:
            return dates_fr[type_sortie]
    return details.get("release_date") or None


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
        normaliser_jeu(jeu)
    return jeux[:5]


# Donne à un jeu les mêmes noms de champs qu'aux films
def normaliser_jeu(jeu):
    jeu["media_type"] = "game"
    jeu["title"] = jeu["name"]
    jeu["type"] = "🎮 Jeu"
    jeu["release_date"] = date_igdb(jeu.get("first_release_date"))
    return jeu


# Recharge un titre à partir de sa clé ("movie-123", "tv-456" ou "game-789").
# Sert aux boutons et menus, qui ne retiennent que cette clé
async def charger_titre(cle):
    type_titre, ident = cle.split("-", 1)
    if type_titre == "game":
        jeux = await appeler_igdb("games", f"fields {CHAMPS_JEU}; where id = {int(ident)};")
        return normaliser_jeu(jeux[0])
    details = await appeler_tmdb(f"{type_titre}/{ident}", {"language": "fr-FR"})
    return normaliser_tmdb(details, type_titre)


# La clé d'un titre : "movie-123", "tv-456" ou "game-789"
def cle_de(titre):
    return f"{titre['media_type']}-{titre['id']}"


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
async def assembler_fiche(titre, resume, affiche, lignes, image, cle_trailer, menu, suivre, similaires):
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

    # Les boutons : trailer et suivre, s'ils ont lieu d'être
    boutons = []
    if cle_trailer:
        boutons.append(BoutonTrailer(cle_trailer))
    if suivre:
        boutons.append(suivre)
    boutons.append(similaires)
    if boutons:
        carte.add_item(discord.ui.ActionRow(*boutons))

    if menu:
        carte.add_item(discord.ui.ActionRow(menu))

    fiche = discord.ui.LayoutView(timeout=None)
    fiche.add_item(carte)
    return fiche


# Les lignes du menu "Pas le bon titre ?" : le texte affiché et la clé du titre
def options_menu(resultats):
    options = []
    for r in resultats[:25]:
        annee = (r.get("release_date") or "?")[:4]
        nom = f"{r['type'][0]} {r['title']} ({annee})"
        options.append(discord.SelectOption(label=nom[:100], value=cle_de(r)))
    return options


# La fiche d'un titre, quel que soit son type.
# "options" : les lignes du menu "Pas le bon titre ?" (ou None pour pas de menu)
async def creer_fiche(titre, options=None):
    if titre["media_type"] == "game":
        return await fiche_jeu(titre, options)
    return await fiche_tmdb(titre, options)


# La fiche d'un film ou d'une série
async def fiche_tmdb(film, options):
    details = await charger_details(film)
    equipe = details.get("credits", {})

    # Type, date de sortie (en France pour un film), note
    if film["media_type"] == "movie":
        sortie = date_sortie_film(details)
    else:
        sortie = film.get("release_date")
    lignes = [f"{film['type']} · 📅 {date_fr(sortie)} · ⭐ {film.get('vote_average', 0):.1f}/10"]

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

    # On peut suivre un film pas encore sorti, ou une série qui continue
    if film["media_type"] == "movie":
        a_suivre = not sortie or sortie > date.today().isoformat()
    else:
        a_suivre = details.get("status") in ("Returning Series", "In Production", "Planned")
    suivre = None
    if a_suivre:
        suivre = BoutonSuivre(cle_de(film))

    return await assembler_fiche(
        film["title"],
        film.get("overview") or "Pas de résumé disponible.",
        affiche,
        lignes,
        image,
        trouver_trailer(details),
        MenuChoix(options) if options and len(options) > 1 else None,
        suivre,
        BoutonSimilaires(cle_de(film)),
    )


# La fiche d'un jeu
async def fiche_jeu(jeu, options):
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

    # On peut suivre un jeu pas encore sorti
    suivre = None
    if not jeu.get("release_date") or jeu["release_date"] > date.today().isoformat():
        suivre = BoutonSuivre(cle_de(jeu))

    return await assembler_fiche(
        jeu["title"], resume, affiche, lignes, image, trailer_jeu(jeu),
        MenuChoix(options) if options and len(options) > 1 else None, suivre,
        BoutonSimilaires(cle_de(jeu))
    )


# Le bouton qui ouvre le trailer sur YouTube
class BoutonTrailer(discord.ui.Button):
    def __init__(self, cle):
        super().__init__(label="Voir le trailer", emoji="▶️", url=f"https://www.youtube.com/watch?v={cle}")


# Les boutons et menus ci-dessous sont "dynamiques" : leur identifiant Discord
# (custom_id) contient tout ce dont ils ont besoin, par exemple "suivre:movie-123".
# Le bot peut donc y répondre même après un redémarrage.

# Le bouton pour suivre un titre : un clic pour suivre, un autre pour arrêter
class BoutonSuivre(discord.ui.DynamicItem[discord.ui.Button], template=r"suivre:(?P<cle>[a-z]+-\d+)"):
    def __init__(self, cle):
        super().__init__(discord.ui.Button(
            label="Suivre", emoji="🔔", style=discord.ButtonStyle.secondary, custom_id=f"suivre:{cle}"
        ))
        self.cle = cle

    # Recrée le bouton à partir de son identifiant, quand quelqu'un clique
    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["cle"])

    async def callback(self, interaction: discord.Interaction):
        # Réponse visible seulement par la personne qui a cliqué
        await interaction.response.defer(ephemeral=True, thinking=True)
        utilisateur = interaction.user.id
        ligne = base.execute(
            "SELECT nom FROM suivis WHERE utilisateur = ? AND cle = ?", (utilisateur, self.cle)
        ).fetchone()

        if ligne:
            base.execute("DELETE FROM suivis WHERE utilisateur = ? AND cle = ?", (utilisateur, self.cle))
            texte = f"🔕 Tu ne suis plus **{ligne[0]}**."
        else:
            nom = (await charger_titre(self.cle))["title"]
            base.execute(
                "INSERT INTO suivis (utilisateur, cle, nom) VALUES (?, ?, ?)", (utilisateur, self.cle, nom)
            )
            quand = "à chaque nouvelle saison" if self.cle.startswith("tv-") else "le jour de la sortie"
            texte = f"🔔 Tu suis **{nom}** : je te mentionnerai dans <#{salon_trailers}> {quand}."
        base.commit()
        await interaction.followup.send(texte, ephemeral=True)


# Trouve jusqu'à 8 titres similaires à un film, une série ou un jeu
async def chercher_similaires(titre):
    if titre["media_type"] == "game":
        jeu = await appeler_igdb("games", f"fields similar_games; where id = {titre['id']};")
        ids = jeu[0].get("similar_games", []) if jeu else []
        if not ids:
            return []
        liste = ", ".join(str(i) for i in ids)
        jeux = await appeler_igdb(
            "games", f"fields {CHAMPS_JEU}; where id = ({liste}) & game_type = {TYPES_JEU}; limit 20;"
        )
        jeux.sort(key=lambda j: j.get("total_rating_count", 0), reverse=True)
        for jeu in jeux:
            normaliser_jeu(jeu)
        return jeux[:8]

    # Films et séries : les recommandations TMDB, ou à défaut les titres "proches"
    type_titre = titre["media_type"]
    resultats = []
    for chemin in ("recommendations", "similar"):
        donnees = await appeler_tmdb(f"{type_titre}/{titre['id']}/{chemin}", {"language": "fr-FR"})
        resultats = donnees.get("results", [])
        if resultats:
            break
    return [normaliser_tmdb(r, type_titre) for r in resultats[:8]]


# Le bouton qui poste la liste des titres similaires
class BoutonSimilaires(discord.ui.DynamicItem[discord.ui.Button], template=r"similaires:(?P<cle>[a-z]+-\d+)"):
    def __init__(self, cle):
        super().__init__(discord.ui.Button(
            label="Similaires", emoji="🔍", style=discord.ButtonStyle.secondary, custom_id=f"similaires:{cle}"
        ))
        self.cle = cle

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["cle"])

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        titre = await charger_titre(self.cle)
        similaires = await chercher_similaires(titre)
        if not similaires:
            await interaction.followup.send(f"Pas de titre similaire trouvé pour **{titre['title']}**.", ephemeral=True)
            return

        lignes = []
        for r in similaires:
            ligne = f"**{r['title']}** ({(r.get('release_date') or '?')[:4]})"
            note = r.get("vote_average") or (r.get("total_rating", 0) / 10)
            if note:
                ligne += f" · ⭐ {note:.1f}"
            lignes.append(ligne)

        carte = discord.ui.Container(accent_colour=discord.Color.gold())
        carte.add_item(discord.ui.TextDisplay(
            f"## 🔍 Si tu as aimé {titre['title']}\n" + "\n".join(lignes)
        ))
        carte.add_item(discord.ui.ActionRow(MenuVoirFiche(similaires)))
        vue = discord.ui.LayoutView(timeout=None)
        vue.add_item(carte)
        await interaction.followup.send(view=vue)


# Le menu "Pas le bon titre ?" en bas de la fiche : chaque ligne porte la clé d'un titre
class MenuChoix(discord.ui.DynamicItem[discord.ui.Select], template=r"choix"):
    def __init__(self, options):
        super().__init__(discord.ui.Select(placeholder="Pas le bon titre ?", options=options, custom_id="choix"))

    # Recrée le menu à partir du message, avec les mêmes lignes
    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(item.options)

    # Appelée quand quelqu'un choisit une ligne du menu
    async def callback(self, interaction: discord.Interaction):
        # On prévient Discord qu'on travaille, la fiche peut prendre quelques secondes
        await interaction.response.defer()
        titre = await charger_titre(self.item.values[0])
        fiche = await creer_fiche(titre, self.item.options)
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


# Poste un trailer et ajoute les réactions pour que le serveur vote
async def poster_trailer(salon, texte):
    message = await salon.send(texte)
    try:
        await message.add_reaction("🔥")
        await message.add_reaction("😴")
    except discord.Forbidden:
        print("Le bot n'a pas le droit d'ajouter des réactions dans ce salon")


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
                    await poster_trailer(salon, message_tmdb(titre, trailers[0]))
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
            await poster_trailer(salon, message_jeu(jeu, choisi["video_id"]))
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


# ---------- 6. Prochainement ----------

# Genres de séries qu'on écarte : documentaire, infos, télé-réalité, feuilleton, talk-show
GENRES_ECARTES = "99|10763|10764|10766|10767"

# La période couverte par /prochainement et le récap du lundi, en jours
DUREE_PROCHAINEMENT = 7


# Les films qui sortent au cinéma en France entre debut et fin
async def films_du_mois(debut, fin):
    donnees = await appeler_tmdb("discover/movie", {
        "language": "fr-FR", "region": "FR", "with_release_type": "2|3",
        "release_date.gte": debut, "release_date.lte": fin, "sort_by": "popularity.desc",
    })

    # La date affichée par TMDB est la date mondiale : on va chercher celle de France
    async def avec_date_fr(film):
        details = await appeler_tmdb(f"movie/{film['id']}", {"append_to_response": "release_dates"})
        film["jour"] = date_sortie_film(details)
        return film

    films = await asyncio.gather(*(avec_date_fr(f) for f in donnees["results"][:15]))
    # On écarte les films peu connus, sauf les films français (souvent peu notés à l'étranger)
    films = [
        f for f in films
        if f["jour"] and debut <= f["jour"] <= fin
        and (f.get("popularity", 0) >= 10 or f.get("original_language") == "fr")
    ][:8]
    for film in films:
        film["media_type"] = "movie"
        film["type"] = "🎬 Film"
    return films


# Les séries dont une nouvelle saison commence entre debut et fin
async def series_du_mois(debut, fin):
    candidates = []
    for page in (1, 2, 3):
        donnees = await appeler_tmdb("discover/tv", {
            "language": "fr-FR", "page": page, "without_genres": GENRES_ECARTES,
            "air_date.gte": debut, "air_date.lte": fin, "sort_by": "popularity.desc",
        })
        candidates += donnees["results"]

    # On garde celles dont le prochain épisode est un épisode 1
    async def premiere(serie):
        details = await appeler_tmdb(f"tv/{serie['id']}", {"language": "fr-FR"})
        prochain = details.get("next_episode_to_air")
        if not prochain or prochain["episode_number"] != 1 or not debut <= (prochain.get("air_date") or "") <= fin:
            return None
        # On écarte les séries peu connues : peu de votes, sauf une nouvelle série
        # populaire (avant sa sortie, personne n'a encore pu la noter)
        nouvelle_et_attendue = prochain["season_number"] == 1 and serie.get("popularity", 0) >= 20
        if details.get("vote_count", 0) >= 20 or nouvelle_et_attendue:
            serie["jour"] = prochain["air_date"]
            serie["saison"] = prochain["season_number"]
            return serie
        return None

    series = await asyncio.gather(*(premiere(s) for s in candidates))
    series = [s for s in series if s][:8]
    for serie in series:
        serie["media_type"] = "tv"
        serie["type"] = "📺 Série"
        serie["title"] = serie["name"]
        serie["release_date"] = serie.get("first_air_date")
    return series


# Les jeux les plus attendus qui sortent entre debut et fin
async def jeux_du_mois(debut, fin):
    secondes = lambda jour: int(datetime.fromisoformat(jour).replace(tzinfo=timezone.utc).timestamp())
    jeux = await appeler_igdb("games", (
        f"fields {CHAMPS_JEU}; "
        f"where first_release_date >= {secondes(debut)} & first_release_date < {secondes(fin) + 86400} "
        f"& game_type = {TYPES_JEU} & hypes >= 10; sort hypes desc; limit 8;"
    ))
    for jeu in jeux:
        normaliser_jeu(jeu)
        jeu["jour"] = jeu["release_date"]
    return jeux


# Fabrique le message /prochainement : la liste de la semaine et un menu pour ouvrir une fiche
async def creer_prochainement():
    debut = date.today().isoformat()
    fin = (date.today() + timedelta(days=DUREE_PROCHAINEMENT)).isoformat()
    films, series, jeux = await asyncio.gather(
        films_du_mois(debut, fin), series_du_mois(debut, fin), jeux_du_mois(debut, fin)
    )

    carte = discord.ui.Container(accent_colour=discord.Color.gold())
    carte.add_item(discord.ui.TextDisplay(f"## 📅 Les sorties de la semaine\nDu {date_fr(debut)} au {date_fr(fin)}"))

    rubriques = [
        ("🎬 Au cinéma", films, lambda f: ""),
        ("📺 Nouvelles saisons", series, lambda s: f" · saison {s['saison']}"),
        ("🎮 Jeux", jeux, lambda j: ""),
    ]
    tous = []
    for titre, liste, suite in rubriques:
        if not liste:
            continue
        liste.sort(key=lambda r: r["jour"])
        lignes = [f"`{date_fr(r['jour'])[:5]}` **{r['title']}**{suite(r)}" for r in liste]
        carte.add_item(discord.ui.TextDisplay(f"### {titre}\n" + "\n".join(lignes)))
        tous += liste

    if not tous:
        carte.add_item(discord.ui.TextDisplay("Rien de prévu pour l'instant."))
    else:
        carte.add_item(discord.ui.ActionRow(MenuVoirFiche(tous)))

    vue = discord.ui.LayoutView(timeout=None)
    vue.add_item(carte)
    return vue


# Le menu "Voir une fiche…" (prochainement, similaires) : choisir un titre poste sa fiche
class MenuVoirFiche(discord.ui.DynamicItem[discord.ui.Select], template=r"voir"):
    # "contenu" : une liste de titres, ou directement les lignes du menu
    def __init__(self, contenu):
        if contenu and isinstance(contenu[0], discord.SelectOption):
            options = contenu
        else:
            options = [
                discord.SelectOption(label=f"{r['type'][0]} {r['title']}"[:100], value=cle_de(r))
                for r in contenu[:25]
            ]
        super().__init__(discord.ui.Select(placeholder="Voir une fiche…", options=options, custom_id="voir"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(item.options)

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        titre = await charger_titre(self.item.values[0])
        await interaction.followup.send(view=await creer_fiche(titre))


# Chaque lundi à 9 h : poste la liste de la semaine dans le salon
@tasks.loop(time=heure(9, 0, tzinfo=ZoneInfo("Europe/Paris")))
async def recap_du_lundi():
    if datetime.now(ZoneInfo("Europe/Paris")).weekday() != 0:
        return
    try:
        await bot.get_channel(salon_trailers).send(view=await creer_prochainement())
    except Exception as erreur:
        print(f"Erreur du récap : {erreur}")


@recap_du_lundi.before_loop
async def avant_recap():
    await bot.wait_until_ready()


# ---------- 7. Rappels de sortie ----------

# Cherche la prochaine sortie d'un titre suivi.
# Renvoie (nom, date "AAAA-MM-JJ", quoi, texte), ou None
async def prochaine_sortie(cle):
    type_titre, ident = cle.split("-", 1)

    if type_titre == "movie":
        details = await appeler_tmdb(f"movie/{ident}", {"language": "fr-FR", "append_to_response": "release_dates"})
        sortie = date_sortie_film(details)
        if sortie:
            return details["title"], sortie, sortie, "sortie au cinéma"

    elif type_titre == "tv":
        details = await appeler_tmdb(f"tv/{ident}", {"language": "fr-FR"})
        # Le jour J, TMDB peut déjà classer l'épisode 1 en "dernier épisode diffusé"
        for episode in (details.get("next_episode_to_air"), details.get("last_episode_to_air")):
            if episode and episode["episode_number"] == 1 and episode.get("air_date"):
                saison = episode["season_number"]
                return details["name"], episode["air_date"], f"S{saison}", f"début de la saison {saison}"

    elif type_titre == "game":
        jeux = await appeler_igdb("games", f"fields name, first_release_date; where id = {int(ident)};")
        if jeux and jeux[0].get("first_release_date"):
            sortie = date_igdb(jeux[0]["first_release_date"])
            return jeux[0]["name"], sortie, sortie, "sortie"

    return None


# Envoie le rappel d'un titre s'il sort aujourd'hui (ou ces 3 derniers jours,
# au cas où le bot était éteint le jour J)
async def rappeler(salon, cle):
    sortie = await prochaine_sortie(cle)
    if not sortie:
        return
    nom, jour, quoi, texte = sortie

    aujourd_hui = date.today()
    if not aujourd_hui - timedelta(days=3) <= date.fromisoformat(jour) <= aujourd_hui:
        return
    if base.execute("SELECT 1 FROM rappels_envoyes WHERE cle = ? AND quoi = ?", (cle, quoi)).fetchone():
        return

    personnes = base.execute("SELECT utilisateur FROM suivis WHERE cle = ?", (cle,)).fetchall()
    mentions = " ".join(f"<@{p[0]}>" for p in personnes)
    quand = "aujourd'hui" if jour == aujourd_hui.isoformat() else f"le {date_fr(jour)}"
    await salon.send(f"🔔 **{nom}** : {texte} {quand} ! {mentions}")

    base.execute("INSERT INTO rappels_envoyes (cle, quoi) VALUES (?, ?)", (cle, quoi))
    # Un film ou un jeu ne sort qu'une fois : on arrête de le suivre
    if not cle.startswith("tv-"):
        base.execute("DELETE FROM suivis WHERE cle = ?", (cle,))
    base.commit()


# Chaque jour à 9 h (heure de Paris) : vérifie les titres suivis
@tasks.loop(time=heure(9, 0, tzinfo=ZoneInfo("Europe/Paris")))
async def envoyer_rappels():
    salon = bot.get_channel(salon_trailers)
    cles = base.execute("SELECT DISTINCT cle FROM suivis").fetchall()
    for (cle,) in cles:
        try:
            await rappeler(salon, cle)
        except Exception as erreur:
            print(f"Erreur de rappel pour {cle} : {erreur}")


@envoyer_rappels.before_loop
async def avant_rappels():
    await bot.wait_until_ready()


# Le menu de /suivis pour arrêter de suivre des titres
class MenuNePlusSuivre(discord.ui.DynamicItem[discord.ui.Select], template=r"neplussuivre"):
    # "contenu" : les lignes (cle, nom) de la base, ou directement les lignes du menu
    def __init__(self, contenu):
        if contenu and isinstance(contenu[0], discord.SelectOption):
            options = contenu
        else:
            options = [discord.SelectOption(label=nom[:100], value=cle) for cle, nom in contenu[:25]]
        super().__init__(discord.ui.Select(
            placeholder="Ne plus suivre…", options=options, max_values=len(options), custom_id="neplussuivre"
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(item.options)

    async def callback(self, interaction: discord.Interaction):
        for cle in self.item.values:
            base.execute("DELETE FROM suivis WHERE utilisateur = ? AND cle = ?", (interaction.user.id, cle))
        base.commit()
        texte, vue = liste_suivis(interaction.user.id)
        await interaction.response.edit_message(content=texte, view=vue)


# Le texte et le menu de /suivis pour une personne
def liste_suivis(utilisateur):
    suivis = base.execute(
        "SELECT cle, nom FROM suivis WHERE utilisateur = ? ORDER BY nom", (utilisateur,)
    ).fetchall()
    if not suivis:
        return "Tu ne suis aucun titre. Clique sur 🔔 Suivre sur une fiche pour en ajouter.", None

    emojis = {"movie": "🎬", "tv": "📺", "game": "🎮"}
    lignes = [f"{emojis[cle.split('-')[0]]} {nom}" for cle, nom in suivis]
    vue = discord.ui.View()
    vue.add_item(MenuNePlusSuivre(suivis))
    return "**Tes titres suivis :**\n" + "\n".join(lignes), vue


# ---------- 8. Commandes ----------

# Répond avec la fiche du premier résultat, ou un message s'il n'y en a pas
async def repondre(interaction, resultats, titre):
    if not resultats:
        await interaction.followup.send(f"Aucun résultat pour « {titre} ».")
        return
    await interaction.followup.send(view=await creer_fiche(resultats[0], options_menu(resultats)))


@tree.command(name="prochainement", description="Les sorties des 7 prochains jours")
async def prochainement(interaction: discord.Interaction):
    await interaction.response.defer()
    await interaction.followup.send(view=await creer_prochainement())


@tree.command(name="suivis", description="Affiche les titres que tu suis")
async def suivis(interaction: discord.Interaction):
    texte, vue = liste_suivis(interaction.user.id)
    if vue:
        await interaction.response.send_message(texte, view=vue, ephemeral=True)
    else:
        await interaction.response.send_message(texte, ephemeral=True)


@tree.command(name="ping", description="Teste si le bot répond")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message("Pong !")


@tree.command(name="film", description="Donne la fiche d'un film")
async def film(interaction: discord.Interaction, titre: str):
    await interaction.response.defer()
    await repondre(interaction, await chercher_tmdb("movie", titre), titre)


@tree.command(name="serie", description="Donne la fiche d'une série et ses prochains épisodes")
async def serie(interaction: discord.Interaction, titre: str):
    await interaction.response.defer()
    await repondre(interaction, await chercher_tmdb("tv", titre), titre)


@tree.command(name="jeu", description="Donne la fiche d'un jeu vidéo")
async def jeu(interaction: discord.Interaction, titre: str):
    await interaction.response.defer()
    await repondre(interaction, await chercher_jeux(titre), titre)


# ---------- 9. Démarrage ----------

# Envoie la liste des commandes à Discord
@bot.event
async def setup_hook():
    # Les boutons et menus qui doivent marcher même après un redémarrage
    bot.add_dynamic_items(MenuChoix, MenuVoirFiche, MenuNePlusSuivre, BoutonSuivre, BoutonSimilaires)
    await tree.sync()
    verifier_trailers.start()
    envoyer_rappels.start()
    recap_du_lundi.start()


@bot.event
async def on_ready():
    print(f"Connecté en tant que {bot.user}")


bot.run(token)
