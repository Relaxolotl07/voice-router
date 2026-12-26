"""Read-only: which servers claudius's bot is in, their owner, voice channels, and the bot's voice permissions."""
import asyncio
from pathlib import Path

import discord

TOKEN = (Path(r"C:\Users\Its4a\Downloads\hunter-global\tools\phone-bridge\.discord-token")).read_text().strip()
client = discord.Client(intents=discord.Intents.default())


@client.event
async def on_ready():
    print("bot:", client.user, client.user.id)
    for g in client.guilds:
        print(f"guild {g.name!r} id={g.id} owner_id={g.owner_id} members~{g.member_count}")
        me = g.me
        for ch in g.voice_channels:
            p = ch.permissions_for(me)
            print(f"  voice {ch.name!r} id={ch.id} connect={p.connect} speak={p.speak} members={[m.id for m in ch.members]}")
        print("  can create channels:", me.guild_permissions.manage_channels)
    await client.close()


asyncio.run(client.start(TOKEN))
