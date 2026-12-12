#!/usr/bin/env python3
import argparse
import asyncio
import hashlib
import json
import logging
import os
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aiohttp import WSMsgType, web

LOG = logging.getLogger("levelup-gates-server")

RANKS = ("E", "D", "C", "B", "A", "S", "N")
CLASSES = ("warrior", "mage", "assassin", "commander")
REVIVE_COST = {"E": 50, "D": 80, "C": 120, "B": 180, "A": 260, "S": 360, "N": 480}
RANK_COINS = {"E": 30, "D": 45, "C": 65, "B": 90, "A": 125, "S": 170, "N": 230}
STUN = [{"urls": "stun:stun.l.google.com:19302"}]
CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "Content-Type, Authorization",
    "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS",
}
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def now() -> float:
    return time.time()


def dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def json_response(data: Any, status: int = 200) -> web.Response:
    return web.Response(
        text=dump(data),
        status=status,
        content_type="application/json",
        headers=CORS,
    )


def normalize_rank(value: Any) -> str:
    rank = str(value or "").upper()
    return rank if rank in RANKS else "E"


def normalize_class(value: Any) -> str:
    cls = str(value or "").lower()
    return cls if cls in CLASSES else "warrior"


def make_code(length: int = 5) -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(length))


def token_id(token: str) -> str:
    return "p" + hashlib.sha1(token.encode("utf-8")).hexdigest()[:12]


def save_hash(data: str) -> str:
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


@dataclass
class Account:
    id: str
    token: str
    name: str = "Странник"
    card: dict = field(default_factory=dict)
    rank: str = "E"
    cls: str = "warrior"
    fcode: str = ""
    ws: Any = None
    room_id: str | None = None
    online: bool = False
    voice: bool = False
    last_seen: float = field(default_factory=now)
    save_data: str | None = None
    save_rev: int = 0
    save_saved_at: float = 0
    save_digest: str = ""
    pending_rewards: list[dict] = field(default_factory=list)
    blocked: set[str] = field(default_factory=set)
    arise_done: set[str] = field(default_factory=set)


@dataclass
class Room:
    id: str
    leader: str
    state: str = "lobby"
    rank: str = "E"
    epoch: int = 0
    members: list[str] = field(default_factory=list)
    ready: dict[str, bool] = field(default_factory=dict)
    cls: dict[str, str] = field(default_factory=dict)
    pstate: dict[str, str] = field(default_factory=dict)
    down_count: dict[str, int] = field(default_factory=dict)
    revived: set[str] = field(default_factory=set)
    voice: set[str] = field(default_factory=set)
    seed: int = 0
    raid: str = ""
    snap: dict | None = None
    started_at: float = 0
    gate: dict | None = None
    seal: dict = field(
        default_factory=lambda: {
            "total": 0,
            "mult": 1,
            "bonus": {},
            "perMember": 0,
            "table": [],
        }
    )
    min: int = 2
    max: int = 3


class RaidServer:
    def __init__(self, game_path: Path, min_raid_seconds: int = 300):
        self.game_path = game_path
        self.min_raid_seconds = min_raid_seconds
        self.accounts: dict[str, Account] = {}
        self.by_id: dict[str, Account] = {}
        self.rooms: dict[str, Room] = {}
        self.queue: list[str] = []
        self.routes = {
            "room.create": self.on_room_create,
            "room.join": self.on_room_join,
            "room.leave": self.on_room_leave,
            "room.ready": self.on_room_ready,
            "room.class": self.on_room_class,
            "room.rank": self.on_room_rank,
            "room.kick": self.on_room_kick,
            "room.start": self.on_room_start,
            "seal.get": self.on_seal_get,
            "snap": self.on_snap,
            "raid.down": self.on_raid_down,
            "raid.revive": self.on_raid_revive,
            "raid.finish": self.on_raid_finish,
            "raid.arise": self.on_raid_arise,
            "raid.invite": self.on_raid_invite,
            "raid.inv.seen": self.on_raid_inv_seen,
            "raid.inv.ans": self.on_raid_inv_ans,
            "mm.join": self.on_mm_join,
            "mm.leave": self.on_mm_leave,
            "voice.on": self.on_voice_on,
            "voice.signal": self.on_voice_signal,
        }

    def account_view(self, acc: Account) -> dict:
        return {
            "id": acc.id,
            "email": "",
            "name": acc.name,
            "old": False,
            "gift": False,
            "squad": None,
            "pass": None,
            "fcode": acc.fcode,
            "rec": None,
            "device": True,
            "rank": acc.rank,
            "cls": acc.cls,
            "card": acc.card,
        }

    def room_view(self, room: Room, viewer_id: str) -> dict:
        viewer = self.by_id.get(viewer_id)
        blocked = viewer.blocked if viewer else set()
        members = []
        for mid in room.members:
            acc = self.by_id.get(mid)
            if not acc:
                continue
            members.append(
                {
                    "id": acc.id,
                    "name": acc.name,
                    "cls": room.cls.get(mid, acc.cls),
                    "rank": acc.rank,
                    "under": 0,
                    "ready": bool(room.ready.get(mid, False)),
                    "online": bool(acc.online and acc.room_id == room.id),
                    "friend": False,
                    "blocked": mid in blocked,
                    "state": room.pstate.get(mid, "in"),
                    "revived": mid in room.revived,
                    "helper": False,
                }
            )
        return {
            "id": room.id,
            "code": room.id,
            "leader": room.leader,
            "state": room.state,
            "rank": room.rank,
            "epoch": room.epoch,
            "members": members,
            "max": room.max,
            "min": room.min,
            "seal": room.seal,
            "raid": room.raid or None,
            "seed": room.seed or None,
            "gate": room.gate,
            "mult": room.seal.get("mult", 1),
            "invites": [],
            "ranks": list(RANKS),
        }

    async def send_ws(self, ws: Any, obj: dict) -> bool:
        if ws is None or getattr(ws, "closed", True):
            return False
        try:
            await ws.send_str(dump(obj))
            return True
        except Exception:
            return False

    async def send_acc(self, acc: Account | None, obj: dict) -> bool:
        if not acc:
            return False
        return await self.send_ws(acc.ws, obj)

    async def reply(self, ws: Any, rid: Any, ok: bool = True, **data: Any) -> None:
        msg = {"t": "re", "rid": rid, "ok": bool(ok)}
        msg.update(data)
        await self.send_ws(ws, msg)

    async def fail(self, ws: Any, rid: Any, error: str, code: str = "error") -> None:
        await self.reply(ws, rid, False, error=error, code=code)

    async def broadcast(self, room: Room, obj: dict, exclude: str | None = None) -> None:
        for mid in list(room.members):
            if mid == exclude:
                continue
            await self.send_acc(self.by_id.get(mid), obj)

    async def broadcast_room(self, room: Room) -> None:
        for mid in list(room.members):
            acc = self.by_id.get(mid)
            if acc:
                await self.send_acc(acc, {"t": "room", "room": self.room_view(room, mid)})

    async def broadcast_voice_peers(self, room: Room) -> None:
        peers = sorted(room.voice)
        for mid in list(room.voice):
            await self.send_acc(
                self.by_id.get(mid),
                {"t": "voice.peers", "peers": peers},
            )

    def apply_card(self, acc: Account, card: Any) -> None:
        if not isinstance(card, dict):
            return
        acc.card = card
        acc.rank = normalize_rank(card.get("r", acc.rank))
        acc.cls = normalize_class(card.get("c", acc.cls))

    def new_account(self, name: str = "", card: Any = None) -> Account:
        token = secrets.token_urlsafe(24)
        acc = Account(
            id=token_id(token),
            token=token,
            name=(str(name or "").strip()[:20] or "Странник"),
            fcode="".join(secrets.choice(CODE_ALPHABET) for _ in range(6)),
        )
        self.apply_card(acc, card)
        self.accounts[token] = acc
        self.by_id[acc.id] = acc
        return acc

    def account_from_request(self, request: web.Request) -> Account | None:
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return None
        return self.accounts.get(auth[7:].strip())

    def room_for(self, acc: Account) -> Room | None:
        if not acc.room_id:
            return None
        room = self.rooms.get(acc.room_id)
        if not room or acc.id not in room.members:
            acc.room_id = None
            return None
        return room

    async def on_hello(self, ws: Any, m: dict) -> Account | None:
        rid = m.get("rid")
        token = str(m.get("token") or "")
        acc = self.accounts.get(token)
        if not acc:
            await self.fail(ws, rid, "Сессия истекла", "auth")
            await ws.close(code=4001, message=b"auth")
            return None
        old = acc.ws
        acc.ws = ws
        if old is not None and old is not ws:
            try:
                await old.close(code=4000, message=b"replaced")
            except Exception:
                pass
        acc.online = True
        acc.last_seen = now()
        name = str(m.get("name") or "").strip()
        if name:
            acc.name = name[:20]
        self.apply_card(acc, m.get("card"))
        room = self.room_for(acc)
        await self.reply(
            ws,
            rid,
            True,
            me=self.account_view(acc),
            room=self.room_view(room, acc.id) if room else None,
        )
        if room:
            await self.broadcast_room(room)
            if room.state == "run":
                await self.send_acc(
                    acc,
                    {
                        "t": "raid.resume",
                        "seed": room.seed,
                        "leader": room.leader,
                        "epoch": room.epoch,
                        "snap": room.snap,
                    },
                )
                state = room.pstate.get(acc.id, "in")
                if state in ("down", "out"):
                    await self.send_acc(
                        acc,
                        {
                            "t": "raid.member",
                            "who": acc.id,
                            "state": state,
                            "online": True,
                            "revived": acc.id in room.revived,
                        },
                    )
        return acc

    async def on_disconnect(self, acc: Account | None, ws: Any) -> None:
        if acc is None or acc.ws is not ws:
            return
        acc.ws = None
        acc.online = False
        acc.last_seen = now()
        acc.voice = False
        if acc.id in self.queue:
            self.queue.remove(acc.id)
        room = self.room_for(acc)
        if not room:
            return
        if acc.id in room.voice:
            room.voice.discard(acc.id)
            for mid in list(room.voice):
                await self.send_acc(
                    self.by_id.get(mid),
                    {"t": "voice.signal", "from": acc.id, "kind": "bye"},
                )
            await self.broadcast_voice_peers(room)
        if room.state == "run":
            await self.broadcast(
                room,
                {
                    "t": "raid.member",
                    "who": acc.id,
                    "state": room.pstate.get(acc.id, "in"),
                    "online": False,
                    "revived": acc.id in room.revived,
                },
            )
        if room.leader == acc.id:
            await self.migrate_leader(room)
        await self.broadcast_room(room)
        asyncio.create_task(self.expire_member(room.id, acc.id))

    async def expire_member(self, room_id: str, member_id: str) -> None:
        await asyncio.sleep(120)
        room = self.rooms.get(room_id)
        if not room or member_id not in room.members:
            return
        acc = self.by_id.get(member_id)
        if acc and acc.online and acc.ws:
            return
        await self.remove_member(room, member_id, notify_closed=False, reason="expired")

    async def migrate_leader(self, room: Room) -> None:
        candidates = [
            mid
            for mid in room.members
            if (acc := self.by_id.get(mid)) and acc.online
        ]
        if not candidates:
            candidates = [mid for mid in room.members if mid in self.by_id]
        if not candidates:
            return
        room.leader = candidates[0]
        room.epoch += 1
        msg = {"t": "room.host", "leader": room.leader, "epoch": room.epoch}
        if room.snap:
            msg["snap"] = room.snap
        await self.broadcast(room, msg)
        await self.broadcast_room(room)

    async def remove_member(
        self,
        room: Room,
        member_id: str,
        notify_closed: bool = False,
        reason: str = "left",
    ) -> None:
        if member_id not in room.members:
            return
        acc = self.by_id.get(member_id)
        was_leader = room.leader == member_id
        was_voice = member_id in room.voice
        room.members.remove(member_id)
        room.ready.pop(member_id, None)
        room.cls.pop(member_id, None)
        room.pstate.pop(member_id, None)
        room.down_count.pop(member_id, None)
        room.revived.discard(member_id)
        room.voice.discard(member_id)
        if acc:
            if acc.room_id == room.id:
                acc.room_id = None
            acc.voice = False
        if not room.members:
            self.rooms.pop(room.id, None)
            if notify_closed and acc:
                await self.send_acc(acc, {"t": "room.closed"})
            return
        if was_voice:
            for mid in list(room.voice):
                await self.send_acc(
                    self.by_id.get(mid),
                    {"t": "voice.signal", "from": member_id, "kind": "bye"},
                )
            await self.broadcast_voice_peers(room)
        if was_leader:
            await self.migrate_leader(room)
        if room.state == "run":
            await self.broadcast(
                room,
                {
                    "t": "raid.member",
                    "who": member_id,
                    "state": "left",
                    "online": False,
                    "revived": False,
                },
            )
        if notify_closed and acc:
            await self.send_acc(acc, {"t": "room.closed"})
        await self.broadcast_room(room)

    async def on_room_create(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        if acc.room_id:
            old = self.room_for(acc)
            if old:
                await self.remove_member(old, acc.id, reason="switch")
        if acc.id in self.queue:
            self.queue.remove(acc.id)
        gate = m.get("gate") if isinstance(m.get("gate"), dict) else None
        rank = normalize_rank((gate or {}).get("rank", acc.rank))
        cls = normalize_class(m.get("cls", acc.cls))
        acc.cls = cls
        room = Room(
            id=make_code(),
            leader=acc.id,
            rank=rank,
            gate=gate,
        )
        self.rooms[room.id] = room
        room.members.append(acc.id)
        room.ready[acc.id] = True
        room.cls[acc.id] = cls
        room.pstate[acc.id] = "in"
        acc.room_id = room.id
        await self.reply(ws, rid, True, room=self.room_view(room, acc.id))
        await self.broadcast_room(room)

    async def on_room_join(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        code = str(m.get("code") or "").strip().upper()
        room = self.rooms.get(code)
        if not room:
            await self.fail(ws, rid, "Лобби не найдено", "no_room")
            return
        if acc.id in room.members:
            await self.reply(ws, rid, True, room=self.room_view(room, acc.id))
            return
        if room.state != "lobby":
            await self.fail(ws, rid, "Рейд уже идёт", "running")
            return
        if len(room.members) >= room.max:
            await self.fail(ws, rid, "Лобби заполнено", "full")
            return
        if acc.room_id:
            old = self.room_for(acc)
            if old:
                await self.remove_member(old, acc.id, reason="switch")
        if acc.id in self.queue:
            self.queue.remove(acc.id)
        cls = normalize_class(m.get("cls", acc.cls))
        acc.cls = cls
        room.members.append(acc.id)
        room.ready[acc.id] = False
        room.cls[acc.id] = cls
        room.pstate[acc.id] = "in"
        acc.room_id = room.id
        await self.reply(ws, rid, True, room=self.room_view(room, acc.id))
        await self.broadcast_room(room)

    async def on_room_leave(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        room = self.room_for(acc)
        if room:
            await self.remove_member(room, acc.id, reason="left")
        await self.reply(ws, rid, True)

    async def on_room_ready(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        room = self.room_for(acc)
        if not room:
            await self.fail(ws, rid, "Ты не в отряде", "no_room")
            return
        if room.state != "lobby":
            await self.fail(ws, rid, "Рейд уже идёт", "running")
            return
        room.ready[acc.id] = bool(m.get("on", True))
        await self.reply(ws, rid, True, room=self.room_view(room, acc.id))
        await self.broadcast_room(room)

    async def on_room_class(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        room = self.room_for(acc)
        if not room:
            await self.fail(ws, rid, "Ты не в отряде", "no_room")
            return
        cls = normalize_class(m.get("cls", acc.cls))
        acc.cls = cls
        room.cls[acc.id] = cls
        await self.reply(ws, rid, True, room=self.room_view(room, acc.id))
        await self.broadcast_room(room)

    async def on_room_rank(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        room = self.room_for(acc)
        if not room:
            await self.fail(ws, rid, "Ты не в отряде", "no_room")
            return
        if room.leader != acc.id:
            await self.fail(ws, rid, "Ранг меняет лидер", "not_leader")
            return
        room.rank = normalize_rank(m.get("rank", room.rank))
        await self.reply(ws, rid, True, rank=room.rank, gate=room.gate)
        await self.broadcast_room(room)

    async def on_room_kick(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        room = self.room_for(acc)
        if not room:
            await self.fail(ws, rid, "Ты не в отряде", "no_room")
            return
        if room.leader != acc.id:
            await self.fail(ws, rid, "Выгоняет лидер", "not_leader")
            return
        who = str(m.get("who") or "")
        if who == room.leader:
            await self.fail(ws, rid, "Лидера выгнать нельзя", "bad_who")
            return
        if who not in room.members:
            await self.fail(ws, rid, "Игрок не в отряде", "bad_who")
            return
        await self.remove_member(room, who, notify_closed=True, reason="kick")
        await self.reply(ws, rid, True)

    async def on_room_start(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        room = self.room_for(acc)
        if not room:
            await self.fail(ws, rid, "Ты не в отряде", "no_room")
            return
        if room.leader != acc.id:
            await self.fail(ws, rid, "Рейд начинает лидер", "not_leader")
            return
        if room.state != "lobby":
            await self.fail(ws, rid, "Рейд уже идёт", "running")
            return
        online = [
            mid
            for mid in room.members
            if (a := self.by_id.get(mid)) and a.online
        ]
        if len(online) < room.min:
            await self.fail(ws, rid, f"Нужно хотя бы {room.min} в сети", "need_more")
            return
        not_ready = [
            mid
            for mid in online
            if mid != room.leader and not room.ready.get(mid, False)
        ]
        if not_ready:
            await self.fail(ws, rid, "Не все готовы", "not_ready")
            return
        room.state = "run"
        room.seed = secrets.randbits(31)
        room.raid = f"raid-{room.id}-{room.seed:x}"
        room.epoch += 1
        room.started_at = now()
        room.snap = None
        room.down_count.clear()
        room.revived.clear()
        for mid in room.members:
            room.pstate[mid] = "in"
        view = self.room_view(room, acc.id)
        start = {
            "t": "raid.start",
            "room": room.id,
            "raid": room.raid,
            "seed": room.seed,
            "leader": room.leader,
            "rank": room.rank,
            "epoch": room.epoch,
            "members": view["members"],
            "players": len(online),
            "seal": {
                "mult": room.seal.get("mult", 1),
                "total": room.seal.get("total", 0),
                "bonus": room.seal.get("bonus", {}),
            },
            "gate": room.gate,
        }
        await self.reply(ws, rid, True)
        await self.broadcast_room(room)
        await self.broadcast(room, start)

    async def on_seal_get(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        room = self.room_for(acc)
        if not room:
            await self.fail(ws, rid, "Ты не в отряде", "no_room")
            return
        await self.reply(ws, rid, True, seal=room.seal)

    async def on_snap(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        room = self.room_for(acc)
        if not room:
            await self.fail(ws, rid, "Ты не в отряде", "no_room")
            return
        data = m.get("d")
        if isinstance(data, dict):
            room.snap = data
        await self.reply(ws, rid, True)

    async def on_rs(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        room = self.room_for(acc)
        if not room:
            return
        out = {"t": "rs", "from": acc.id, "d": m.get("d")}
        to = str(m.get("to") or "")
        if to:
            if to in room.members:
                await self.send_acc(self.by_id.get(to), out)
            return
        await self.broadcast(room, out, exclude=acc.id)

    async def on_raid_down(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        room = self.room_for(acc)
        if not room:
            await self.fail(ws, rid, "Ты не в отряде", "no_room")
            return
        if room.state != "run":
            await self.fail(ws, rid, "Рейд не идёт", "not_run")
            return
        who = str(m.get("who") or acc.id)
        if who not in room.members:
            await self.fail(ws, rid, "Игрок не в отряде", "bad_who")
            return
        room.down_count[who] = room.down_count.get(who, 0) + 1
        state = "out" if room.down_count[who] >= 2 or who in room.revived else "down"
        room.pstate[who] = state
        await self.reply(ws, rid, True)
        await self.broadcast(
            room,
            {
                "t": "raid.member",
                "who": who,
                "state": state,
                "online": True,
                "revived": who in room.revived,
            },
        )

    async def on_raid_revive(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        room = self.room_for(acc)
        if not room:
            await self.fail(ws, rid, "Ты не в отряде", "no_room")
            return
        if room.state != "run":
            await self.fail(ws, rid, "Рейд не идёт", "not_run")
            return
        who = str(m.get("who") or "")
        if who not in room.members:
            await self.fail(ws, rid, "Игрок не в отряде", "bad_who")
            return
        if room.pstate.get(who) != "down":
            await self.fail(ws, rid, "Игрока нельзя поднять", "not_down")
            return
        room.pstate[who] = "in"
        room.revived.add(who)
        cost = REVIVE_COST.get(room.rank, 100)
        await self.reply(ws, rid, True)
        await self.broadcast(
            room,
            {
                "t": "raid.revive",
                "who": who,
                "by": acc.id,
                "cost": cost,
            },
        )

    async def on_raid_finish(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        room = self.room_for(acc)
        if not room:
            await self.fail(ws, rid, "Ты не в отряде", "no_room")
            return
        if room.state != "run":
            await self.fail(ws, rid, "Рейд не идёт", "not_run")
            return
        room.state = "ended"
        win = bool(m.get("win"))
        wipe = bool(m.get("wipe"))
        duration_ms = max(0, int((now() - room.started_at) * 1000))
        too_fast = win and duration_ms < self.min_raid_seconds * 1000
        result = "win" if win and not too_fast else ("too_fast" if win else "loss")
        stats = m.get("stats") if isinstance(m.get("stats"), dict) else {}
        members = list(room.members)
        for mid in members:
            stats.setdefault(mid, {"dmg": 0, "heal": 0, "tank": 0, "obj": 0})
        mvp = ""
        if stats:
            mvp = max(
                stats,
                key=lambda mid: int((stats.get(mid) or {}).get("dmg", 0) or 0),
            )
        base_coins = RANK_COINS.get(room.rank, 30)
        coins = base_coins + 10 * max(0, len(members) - 1)
        rewards = {}
        for mid in members:
            reward = {
                "coins": coins,
                "xp": 15 + 5 * max(0, len(members) - 1),
                "mana": 8 + 2 * max(0, len(members) - 1),
            }
            if mid == mvp:
                reward["coins"] = int(round(coins * 1.25))
                reward["mvp"] = True
            rewards[mid] = reward
            target = self.by_id.get(mid)
            if target:
                target.pending_rewards.append(
                    {
                        "raid": room.raid,
                        "reward": reward,
                        "rank": room.rank,
                        "claimed": False,
                    }
                )
        end = {
            "t": "raid.end",
            "raid": room.raid,
            "result": result,
            "rank": room.rank,
            "dur": duration_ms,
            "rewards": rewards,
            "stats": stats,
            "mvp": mvp,
            "burned": result != "win" or wipe,
            "wipe": wipe,
            "sealLost": 0,
        }
        await self.reply(ws, rid, True)
        await self.broadcast(room, end)
        room.state = "lobby"
        room.raid = ""
        room.seed = 0
        room.snap = None
        room.revived.clear()
        room.down_count.clear()
        for mid in room.members:
            room.pstate[mid] = "in"
            room.ready[mid] = mid == room.leader
        await self.broadcast_room(room)

    async def on_raid_arise(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        raid = str(m.get("raid") or "")
        if not raid:
            await self.fail(ws, rid, "Нет рейда", "bad_raid")
            return
        if raid in acc.arise_done:
            await self.fail(ws, rid, "Попытка уже была", "already")
            return
        acc.arise_done.add(raid)
        success = secrets.randbelow(100) < 35
        await self.reply(
            ws,
            rid,
            True,
            success=success,
            boss={"kit": "trigate", "name": "Трёхликий Привратник"},
        )

    async def on_raid_invite(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        room = self.room_for(acc)
        if not room:
            await self.fail(ws, rid, "Ты не в отряде", "no_room")
            return
        target_ids = m.get("to")
        if not isinstance(target_ids, list):
            target_ids = []
        sent = 0
        for target_id in target_ids:
            target = self.by_id.get(str(target_id))
            if target and target.online:
                await self.send_acc(
                    target,
                    {
                        "t": "invite",
                        "room": {
                            "from": acc.name,
                            "rank": room.rank,
                            "code": room.id,
                        },
                    },
                )
                sent += 1
        await self.reply(ws, rid, True, sent=sent, room=self.room_view(room, acc.id))

    async def on_raid_inv_seen(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        await self.reply(ws, rid, True)

    async def on_raid_inv_ans(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        await self.reply(ws, rid, True)

    async def on_mm_join(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        if acc.room_id:
            await self.fail(ws, rid, "Ты уже в отряде", "in_room")
            return
        if acc.id not in self.queue:
            self.queue.append(acc.id)
        await self.reply(ws, rid, True, rank=acc.rank)
        await self.try_match()

    async def on_mm_leave(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        if acc.id in self.queue:
            self.queue.remove(acc.id)
        await self.reply(ws, rid, True)

    async def try_match(self) -> None:
        while len(self.queue) >= 2:
            ids = []
            while self.queue and len(ids) < 2:
                mid = self.queue.pop(0)
                acc = self.by_id.get(mid)
                if acc and acc.online and not acc.room_id:
                    ids.append(mid)
            if len(ids) < 2:
                for mid in ids:
                    if mid not in self.queue:
                        self.queue.append(mid)
                return
            first = self.by_id[ids[0]]
            second = self.by_id[ids[1]]
            room = Room(id=make_code(), leader=first.id, rank=max(first.rank, second.rank))
            self.rooms[room.id] = room
            for acc in (first, second):
                room.members.append(acc.id)
                room.ready[acc.id] = True
                room.cls[acc.id] = acc.cls
                room.pstate[acc.id] = "in"
                acc.room_id = room.id
            await self.broadcast_room(room)
            for acc in (first, second):
                await self.send_acc(
                    acc,
                    {"t": "mm.found", "room": room.id, "rank": room.rank},
                )

    async def on_voice_on(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        room = self.room_for(acc)
        if not room:
            await self.fail(ws, rid, "Голос только в отряде", "no_room")
            return
        if m.get("on"):
            room.voice.add(acc.id)
            acc.voice = True
            await self.reply(ws, rid, True, iceServers=STUN, turn=False)
            await self.broadcast_voice_peers(room)
            return
        room.voice.discard(acc.id)
        acc.voice = False
        await self.reply(ws, rid, True)
        for mid in list(room.voice):
            await self.send_acc(
                self.by_id.get(mid),
                {"t": "voice.signal", "from": acc.id, "kind": "bye"},
            )
        await self.broadcast_voice_peers(room)

    async def on_voice_signal(self, acc: Account, ws: Any, rid: Any, m: dict) -> None:
        room = self.room_for(acc)
        if not room:
            await self.fail(ws, rid, "Голос только в отряде", "no_room")
            return
        target = self.by_id.get(str(m.get("to") or ""))
        if target and target.room_id == room.id:
            await self.send_acc(
                target,
                {
                    "t": "voice.signal",
                    "from": acc.id,
                    "kind": m.get("kind"),
                    "d": m.get("d"),
                },
            )
        await self.reply(ws, rid, True)

    async def dispatch(self, acc: Account, ws: Any, m: dict) -> None:
        t = m.get("t")
        rid = m.get("rid")
        if t == "rs":
            await self.on_rs(acc, ws, rid, m)
            return
        handler = self.routes.get(t)
        if handler is None:
            await self.fail(ws, rid, "Неизвестный запрос", "unknown")
            return
        await handler(acc, ws, rid, m)

    async def ws_handler(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(
            protocols=("gates.v1",),
            heartbeat=25,
            max_msg_size=256 * 1024,
        )
        await ws.prepare(request)
        acc: Account | None = None
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except Exception:
                    continue
                if not isinstance(data, dict):
                    continue
                if data.get("t") == "hello":
                    acc = await self.on_hello(ws, data)
                    if acc is None:
                        return ws
                    continue
                if acc is None:
                    await self.fail(ws, data.get("rid"), "Сначала hello", "auth")
                    await ws.close(code=4001, message=b"auth")
                    return ws
                try:
                    await self.dispatch(acc, ws, data)
                except Exception:
                    LOG.exception("request failed: %s", data.get("t"))
                    await self.fail(ws, data.get("rid"), "Ошибка сервера", "internal")
        except Exception:
            LOG.exception("ws loop failed")
        finally:
            await self.on_disconnect(acc, ws)
        return ws

    async def http_device(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        acc = self.new_account(body.get("name", ""), body.get("card"))
        LOG.info("device account %s %s", acc.id, acc.name)
        return json_response({"token": acc.token, "account": self.account_view(acc)})

    async def http_hello(self, request: web.Request) -> web.Response:
        return json_response({"ok": True, "providers": {"device": True, "email": False}})

    async def http_health(self, request: web.Request) -> web.Response:
        return json_response(
            {
                "ok": True,
                "accounts": len(self.accounts),
                "rooms": len(self.rooms),
                "queued": len(self.queue),
            }
        )

    async def http_me(self, request: web.Request) -> web.Response:
        acc = self.account_from_request(request)
        if not acc:
            return json_response({"error": "auth"}, 401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if isinstance(body, dict):
            name = str(body.get("name") or "").strip()
            if name:
                acc.name = name[:20]
            self.apply_card(acc, body.get("card"))
        return json_response(self.account_view(acc))

    async def http_save(self, request: web.Request) -> web.Response:
        acc = self.account_from_request(request)
        if not acc:
            return json_response({"error": "auth"}, 401)
        if request.method == "GET":
            if request.query.get("meta"):
                if not acc.save_rev:
                    return json_response({"rev": 0})
                return json_response(
                    {
                        "rev": acc.save_rev,
                        "hash": acc.save_digest,
                        "savedAt": acc.save_saved_at,
                        "level": 0,
                    }
                )
            if not acc.save_rev or acc.save_data is None:
                return json_response({})
            return json_response(
                {
                    "rev": acc.save_rev,
                    "data": acc.save_data,
                    "savedAt": acc.save_saved_at,
                    "level": 0,
                }
            )
        try:
            body = await request.json()
        except Exception:
            body = {}
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, str):
            return json_response({"error": "bad_data"}, 400)
        acc.save_rev += 1
        acc.save_data = data
        acc.save_digest = save_hash(data)
        saved_at = body.get("savedAt") if isinstance(body, dict) else None
        acc.save_saved_at = float(saved_at or now())
        return json_response({"rev": acc.save_rev, "hash": acc.save_digest})

    async def http_limits(self, request: web.Request) -> web.Response:
        acc = self.account_from_request(request)
        if not acc:
            return json_response({"error": "auth"}, 401)
        return json_response(
            {
                "perDay": 2,
                "today": 0,
                "ok": True,
                "until": 0,
            }
        )

    async def http_rewards(self, request: web.Request) -> web.Response:
        acc = self.account_from_request(request)
        if not acc:
            return json_response({"error": "auth"}, 401)
        items = [item for item in acc.pending_rewards if not item.get("claimed")]
        return json_response({"items": items})

    async def http_reward_claim(self, request: web.Request) -> web.Response:
        acc = self.account_from_request(request)
        if not acc:
            return json_response({"error": "auth"}, 401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        raid = str(body.get("raid") or "") if isinstance(body, dict) else ""
        for item in acc.pending_rewards:
            if item.get("raid") == raid:
                item["claimed"] = True
        return json_response({"ok": True})

    async def http_rating(self, request: web.Request) -> web.Response:
        acc = self.account_from_request(request)
        if not acc:
            return json_response({"error": "auth"}, 401)
        return json_response({"items": [], "rank": request.query.get("rank", acc.rank)})

    async def http_arise(self, request: web.Request) -> web.Response:
        acc = self.account_from_request(request)
        if not acc:
            return json_response({"error": "auth"}, 401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        raid = str(body.get("raid") or "") if isinstance(body, dict) else ""
        if not raid:
            return json_response({"error": "bad_raid"}, 400)
        if raid in acc.arise_done:
            return json_response({"error": "Попытка уже была"}, 409)
        acc.arise_done.add(raid)
        return json_response(
            {
                "success": secrets.randbelow(100) < 35,
                "boss": {"kit": "trigate", "name": "Трёхликий Привратник"},
            }
        )

    async def http_block(self, request: web.Request) -> web.Response:
        acc = self.account_from_request(request)
        if not acc:
            return json_response({"error": "auth"}, 401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if isinstance(body, dict):
            who = str(body.get("who") or "")
            if who:
                if body.get("on", True):
                    acc.blocked.add(who)
                else:
                    acc.blocked.discard(who)
        return json_response({"ok": True})

    async def http_ok(self, request: web.Request) -> web.Response:
        acc = self.account_from_request(request)
        if not acc:
            return json_response({"error": "auth"}, 401)
        return json_response({"ok": True})

    async def http_empty(self, request: web.Request) -> web.Response:
        acc = self.account_from_request(request)
        if not acc:
            return json_response({"error": "auth"}, 401)
        return json_response({"items": [], "ok": True})

    async def http_game(self, request: web.Request) -> web.StreamResponse:
        response = web.FileResponse(self.game_path)
        response.headers["Cache-Control"] = "no-store"
        return response

    async def http_config(self, request: web.Request) -> web.Response:
        proto = request.headers.get("X-Forwarded-Proto", request.scheme)
        host = request.headers.get("X-Forwarded-Host", request.host)
        response = json_response({"api": f"{proto}://{host}"})
        response.headers["Cache-Control"] = "no-store"
        return response

    async def http_fallback(self, request: web.Request) -> web.Response:
        if request.path.startswith("/v1/"):
            return json_response({"error": "not_found"}, 404)
        return web.Response(text="not found", status=404, headers=CORS)


@web.middleware
async def cors_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    if request.method == "OPTIONS":
        return web.Response(status=204, headers=CORS)
    response = await handler(request)
    if isinstance(response, web.Response):
        response.headers.update(CORS)
    return response


def create_app(state: RaidServer) -> web.Application:
    app = web.Application(middlewares=[cors_middleware], client_max_size=32 * 1024 * 1024)
    app["state"] = state
    app.router.add_get("/", state.http_game)
    app.router.add_get("/index.html", state.http_game)
    app.router.add_get("/config.json", state.http_config)
    app.router.add_get("/healthz", state.http_health)
    app.router.add_get("/health", state.http_health)
    app.router.add_get("/v1/ws", state.ws_handler)
    app.router.add_get("/v1/hello", state.http_hello)
    app.router.add_post("/v1/auth/device", state.http_device)
    app.router.add_get("/v1/me", state.http_me)
    app.router.add_post("/v1/me", state.http_me)
    app.router.add_get("/v1/save", state.http_save)
    app.router.add_put("/v1/save", state.http_save)
    app.router.add_get("/v1/save/history", state.http_empty)
    app.router.add_post("/v1/save/restore", state.http_ok)
    app.router.add_get("/v1/raid/limits", state.http_limits)
    app.router.add_get("/v1/raid/rewards", state.http_rewards)
    app.router.add_post("/v1/raid/rewards/claim", state.http_reward_claim)
    app.router.add_get("/v1/raid/rating", state.http_rating)
    app.router.add_post("/v1/raid/arise", state.http_arise)
    app.router.add_post("/v1/block", state.http_block)
    app.router.add_post("/v1/report", state.http_ok)
    app.router.add_get("/v1/friends", state.http_empty)
    app.router.add_post("/v1/friends/add", state.http_ok)
    app.router.add_post("/v1/friends/accept", state.http_ok)
    app.router.add_post("/v1/friends/decline", state.http_ok)
    app.router.add_post("/v1/friends/remove", state.http_ok)
    app.router.add_get("/v1/squad/chat", state.http_empty)
    app.router.add_post("/v1/squad/chat", state.http_ok)
    app.router.add_route("*", "/{tail:.*}", state.http_fallback)
    return app


def main() -> None:
    local_game = Path(__file__).with_name("index.html")
    default_game = local_game if local_game.exists() else Path("/home/the_best/levelup-gates/index.html")
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8080")))
    parser.add_argument(
        "--game",
        default=os.environ.get("GAME_PATH", str(default_game)),
    )
    parser.add_argument(
        "--min-raid-seconds",
        type=int,
        default=int(os.environ.get("MIN_RAID_SECONDS", "300")),
    )
    parser.add_argument("--log-level", default=os.environ.get("LOG_LEVEL", "INFO"))
    args = parser.parse_args()
    logging.basicConfig(
        level=getattr(logging, str(args.log_level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    game_path = Path(args.game)
    if not game_path.exists():
        raise SystemExit(f"game not found: {game_path}")
    state = RaidServer(game_path, args.min_raid_seconds)
    app = create_app(state)
    LOG.info("serving %s on http://%s:%s", game_path, args.host, args.port)
    web.run_app(app, host=args.host, port=args.port, print=None)


if __name__ == "__main__":
    main()
