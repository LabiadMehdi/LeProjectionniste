import os
import discord
from discord import app_commands
from dotenv import load_dotenv

load_dotenv()
token = os.environ["DISCORD_TOKEN"]

bot = discord.Client(intents=discord.Intents.default())
tree = app_commands.CommandTree(bot)

@tree.command(name="ping", description="Teste si le bot répond")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message("Pong !")

@tree.command(name="sortie", description="Donne la date de sortie d'un titre")
async def sortie(interaction: discord.Interaction, titre: str):
    await interaction.response.send_message(f"{interaction.user.display_name} cherches : {titre}")

@bot.event
async def setup_hook():
    await tree.sync()

@bot.event
async def on_ready():
    print(f"Connecté en tant que {bot.user}")

bot.run(token)