import os
import discord
import aiohttp
from discord import app_commands
from dotenv import load_dotenv

load_dotenv()
token = os.environ["DISCORD_TOKEN"]
tmdb_token = os.environ["TMDB_TOKEN"]

async def chercher_films(titre: str):
    async with aiohttp.ClientSession() as session:
        async with session.get(
            "https://api.themoviedb.org/3/search/multi",
            params={"query": titre, "language": "fr-FR"},
            headers={"Authorization": f"Bearer {tmdb_token}"},
        ) as reponse:
            donnees = await reponse.json()
        resultats = []
    for r in donnees["results"]:
        if r["media_type"] == "movie":
            r["type"] = "🎬 Film"
            resultats.append(r)
        elif r["media_type"] == "tv":
            r["type"] = "📺 Série"
            r["title"] = r["name"]
            r["release_date"] = r.get("first_air_date")
            resultats.append(r)

    return resultats[:5]

bot = discord.Client(intents=discord.Intents.default())
tree = app_commands.CommandTree(bot)

@tree.command(name="ping", description="Teste si le bot répond")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message("Pong !")

def creer_carte(film):
    carte = discord.Embed(
        title=film["title"],
        description=film.get("overview") or "Pas de résumé disponible.",
        color=discord.Color.gold(),
    )
    carte.add_field(name="📅 Sortie", value=film.get("release_date") or "Inconnue")
    carte.add_field(name="⭐ Note", value=f"{film.get('vote_average', 0):.1f}/10")

    if film.get("poster_path"):
        carte.set_thumbnail(url=f"https://image.tmdb.org/t/p/w342{film['poster_path']}")
    if film.get("backdrop_path"):
        carte.set_image(url=f"https://image.tmdb.org/t/p/w780{film['backdrop_path']}")

    return carte

class MenuFilms(discord.ui.Select):
    def __init__(self, films):
        options = []
        for i, film in enumerate(films):
            annee = (film.get("release_date") or "?")[:4]
            nom = f"{film['type'][0]} {film['title']} ({annee})"
            options.append(discord.SelectOption(label=nom[:100], value=str(i)))

        super().__init__(placeholder="Pas le bon titre ?", options=options)
        self.films = films

    async def callback(self, interaction: discord.Interaction):
        film = self.films[int(self.values[0])]
        await interaction.response.edit_message(embed=creer_carte(film))

@tree.command(name="sortie", description="Donne la date de sortie d'un titre")
async def sortie(interaction: discord.Interaction, titre: str):
    films = await chercher_films(titre)

    if not films:
        await interaction.response.send_message(f"Aucun résultat pour « {titre} ».")
        return

    vue = discord.ui.View()
    vue.add_item(MenuFilms(films))
    await interaction.response.send_message(embed=creer_carte(films[0]), view=vue)

@bot.event
async def setup_hook():
    await tree.sync()

@bot.event
async def on_ready():
    print(f"Connecté en tant que {bot.user}")

bot.run(token)