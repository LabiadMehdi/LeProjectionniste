import os
from datetime import date
import aiohttp
import discord
from discord import app_commands
from dotenv import load_dotenv

# ---------- 1. Configuration ----------

load_dotenv()
token = os.environ["DISCORD_TOKEN"]
tmdb_token = os.environ["TMDB_TOKEN"]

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


# ---------- 3. Affichage ----------

# Fabrique la carte d'un film ou d'une série
def creer_carte(film):
    carte = discord.Embed(
        title=film["title"],
        description=film.get("overview") or "Pas de résumé disponible.",
        color=discord.Color.gold(),
    )
    carte.add_field(name="Type", value=film["type"])
    carte.add_field(name="📅 Sortie", value=film.get("release_date") or "Inconnue")
    carte.add_field(name="⭐ Note", value=f"{film.get('vote_average', 0):.1f}/10")

    if film.get("poster_path"):
        carte.set_thumbnail(url=f"https://image.tmdb.org/t/p/w342{film['poster_path']}")
    if film.get("backdrop_path"):
        carte.set_image(url=f"https://image.tmdb.org/t/p/w780{film['backdrop_path']}")

    return carte


# Le menu déroulant sous la carte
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
        await interaction.response.edit_message(embed=creer_carte(film))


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


# ---------- 4. Commandes ----------

@tree.command(name="ping", description="Teste si le bot répond")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message("Pong !")


@tree.command(name="sortie", description="Donne la date de sortie d'un titre")
async def sortie(interaction: discord.Interaction, titre: str):
    films = await chercher_films(titre)

    if not films:
        await interaction.response.send_message(f"Aucun résultat pour « {titre} ».")
        return

    vue = discord.ui.View()
    vue.add_item(MenuFilms(films))
    await interaction.response.send_message(embed=creer_carte(films[0]), view=vue)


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


# ---------- 5. Démarrage ----------

# Envoie la liste des commandes à Discord
@bot.event
async def setup_hook():
    await tree.sync()


@bot.event
async def on_ready():
    print(f"Connecté en tant que {bot.user}")


bot.run(token)