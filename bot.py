import os
import discord
from discord import app_commands  # nouveau
from dotenv import load_dotenv

load_dotenv()
token = os.environ["DISCORD_TOKEN"]

bot = discord.Client(intents=discord.Intents.default())
tree = app_commands.CommandTree(bot)  # nouveau

# nouveau
@tree.command(name="ping", description="Teste si le bot répond")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message("Pong !")

# nouveau
@bot.event
async def setup_hook():
    await tree.sync()

@bot.event
async def on_ready():
    print(f"Connecté en tant que {bot.user}")

bot.run(token)