import asyncio
import json
import os
import time

import discord
from discord import app_commands
from discord.ext import tasks
from dotenv import load_dotenv

load_dotenv()
OWNER_ID = int(os.environ["OWNER_ID"])
# Bot bu kadar saat sonra kendini kapatir (workflow onu yeniden baslatir). 0 = sinirsiz.
RUN_SECONDS = int(float(os.environ.get("RUN_HOURS", "0")) * 3600)
STATE_FILE = os.environ.get("STATE_FILE", "ses_durumu.json")
ROLE_SUFFIX = " saat kaldı"

intents = discord.Intents.default()  # guilds + voice_states dahil
client = discord.Client(intents=intents)
tree = app_commands.CommandTree(client)

# state = {"guild_id": {"user_id": {"join": unix_ts, "awarded": saat, "best": saat}}}
state: dict = {}


def load_state():
    global state
    try:
        with open(STATE_FILE) as f:
            state = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        state = {}


def save_state():
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, STATE_FILE)


def entry(guild_id: int, user_id: int) -> dict:
    return state.setdefault(str(guild_id), {}).setdefault(
        str(user_id), {"join": None, "awarded": 0, "best": 0}
    )


def hour_of(role: discord.Role):
    if role.name.endswith(ROLE_SUFFIX):
        num = role.name[: -len(ROLE_SUFFIX)]
        if num.isdigit():
            return int(num)
    return None


async def give_hour_role(member: discord.Member, hours: int):
    """'X saat kaldı' rolunu yoksa olusturur, varsa onu kullanir; eski saat rollerini kaldirir."""
    guild = member.guild
    name = f"{hours}{ROLE_SUFFIX}"
    role = discord.utils.get(guild.roles, name=name)
    if role is None:
        role = await guild.create_role(name=name, reason="Seste kalma suresi")
    old = [r for r in member.roles if hour_of(r) is not None and r != role]
    if old:
        await member.remove_roles(*old, reason="Yeni ses suresi rolu")
    if role not in member.roles:
        await member.add_roles(role, reason="Seste kalma suresi")


async def dm(member: discord.Member, text: str):
    try:
        await member.send(text)
    except (discord.Forbidden, discord.HTTPException):
        pass  # kullanicinin DM'leri kapali


def sync_voice_members():
    """Su an seste olanlari takibe al, seste olmayanlarin oturumunu bitir."""
    now = time.time()
    in_voice = set()
    for guild in client.guilds:
        for channel in guild.voice_channels + guild.stage_channels:
            for m in channel.members:
                if m.bot:
                    continue
                in_voice.add((str(guild.id), str(m.id)))
                e = entry(guild.id, m.id)
                if e["join"] is None:
                    e["join"] = now
                    e["awarded"] = 0
    for gid, users in state.items():
        for uid, e in users.items():
            if (gid, uid) not in in_voice:
                e["join"] = None
                e["awarded"] = 0
    save_state()


@client.event
async def on_voice_state_update(member: discord.Member, before, after):
    if member.bot:
        return
    e = entry(member.guild.id, member.id)
    if before.channel is None and after.channel is not None:
        e["join"] = time.time()
        e["awarded"] = 0
    elif after.channel is None:
        joined = e["join"]
        e["join"] = None
        e["awarded"] = 0
        save_state()
        if joined is not None:
            secs = int(time.time() - joined)
            h, rest = divmod(secs, 3600)
            m, s = divmod(rest, 60)
            if h:
                sure = f"{h} saat {m} dakika"
            elif m:
                sure = f"{m} dakika {s} saniye"
            else:
                sure = f"{s} saniye"
            await dm(
                member,
                f"**{member.guild.name}** sunucusunda sesten çıktın. Toplam **{sure}** seste kaldın. 👋",
            )
        return
    save_state()


@tasks.loop(minutes=1)
async def voice_check():
    now = time.time()
    for guild in client.guilds:
        users = state.get(str(guild.id), {})
        for uid, e in list(users.items()):
            if e["join"] is None:
                continue
            hours = int((now - e["join"]) // 3600)
            if hours < 1 or hours <= e["awarded"]:
                continue
            member = guild.get_member(int(uid))
            if member is None:
                try:
                    member = await guild.fetch_member(int(uid))
                except discord.HTTPException:
                    continue
            e["awarded"] = hours
            await dm(member, f"**{guild.name}** sunucusunda seste **{hours} saat** kaldın! 🎧")
            if hours > e.get("best", 0):
                e["best"] = hours
                try:
                    await give_hour_role(member, hours)
                except discord.Forbidden:
                    print(f"[{guild.name}] Rol yetkisi yok (Rolleri Yonet izni gerekli).")
                except discord.HTTPException as err:
                    print(f"[{guild.name}] Rol hatasi: {err}")
    save_state()


@voice_check.error
async def voice_check_error(err):
    print(f"voice_check hatasi: {err!r}")
    voice_check.restart()


class Panel(discord.ui.View):
    async def interaction_check(self, i):
        return i.user.id == OWNER_ID

    @discord.ui.button(label="Ping")
    async def ping(self, i, button):
        await i.response.send_message(f"{round(client.latency * 1000)} ms", ephemeral=True)

    @discord.ui.button(label="Sesteki süreler")
    async def sureler(self, i, button):
        now = time.time()
        lines = []
        for guild in client.guilds:
            for uid, e in state.get(str(guild.id), {}).items():
                if e["join"] is None:
                    continue
                mins = int((now - e["join"]) // 60)
                lines.append(f"{guild.name}: <@{uid}> — {mins // 60} sa {mins % 60} dk")
        await i.response.send_message(
            "\n".join(lines[:40]) or "Şu an seste kimse yok.", ephemeral=True
        )


@tree.command(name="panel", description="Panel")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def panel(i: discord.Interaction):
    if i.user.id != OWNER_ID:
        return await i.response.send_message("Yetkin yok.", ephemeral=True)
    await i.response.send_message("ceyobot paneli", view=Panel(), ephemeral=True)


async def stop_later():
    await asyncio.sleep(RUN_SECONDS)
    print(f"{RUN_SECONDS / 3600} saat doldu, yeniden baslatmak icin kapaniyor.")
    save_state()
    await client.close()


@client.event
async def setup_hook():
    load_state()
    await tree.sync()
    if RUN_SECONDS > 0:
        asyncio.create_task(stop_later())


@client.event
async def on_ready():
    sync_voice_members()
    if not voice_check.is_running():
        voice_check.start()
    print(f"{client.user} hazir, {len(client.guilds)} sunucu izleniyor.")


client.run(os.environ["DISCORD_TOKEN"])
