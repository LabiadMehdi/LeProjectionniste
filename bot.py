import os
import discord
from dotenv import load_dotenv

load_dotenv()
token = os.environ["DISCORD_TOKEN"]

bot = discord.Client(intents=discord.Intents.default())

@bot.event
async def on_ready():
    print(f"Connecté en tant que {bot.user}")

bot.run(token)