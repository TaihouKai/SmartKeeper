"""engine 自己的表：局、玩家、回合。"""

from __future__ import annotations

import json
from typing import Any

import sqlalchemy as sa
from pydantic import JsonValue

from smartkeeper.contracts import Game, GameSettings, NotFound, Player, Round, SaveInfo, SavePlayer

metadata = sa.MetaData()

game = sa.Table(
    "game",
    metadata,
    sa.Column("id", sa.String, primary_key=True),
    sa.Column("name", sa.String, nullable=False),
    sa.Column("status", sa.String, nullable=False),
    sa.Column("rulepack_id", sa.String, nullable=False),
    sa.Column("rulepack_version", sa.Integer, nullable=False),
    sa.Column("map_id", sa.String, nullable=True),
    sa.Column("scenario_public", sa.Text, nullable=False),
    sa.Column("scenario_kp", sa.Text, nullable=False),
    sa.Column("settings", sa.Text, nullable=False),
    sa.Column("current_round", sa.Integer, nullable=False, default=0),
    sa.Column("created_at", sa.String, nullable=False),
    # 剧本的名字（资料里的目录名）；很早建的局没记
    sa.Column("scenario", sa.String, nullable=True),
)

player = sa.Table(
    "player",
    metadata,
    sa.Column("id", sa.String, primary_key=True),
    sa.Column("game_id", sa.String, sa.ForeignKey("game.id"), nullable=False),
    sa.Column("display_name", sa.String, nullable=False),
    sa.Column("token_hash", sa.String, nullable=False, unique=True),
    sa.Column("ui_language", sa.String, nullable=False, default="zh"),
    sa.Column("active", sa.Boolean, nullable=False, default=True),
    sa.Column("created_at", sa.String, nullable=False),
    # 没提交的角色卡（建角表单自动保存的，原样存 JSON，不校验）
    sa.Column("character_draft", sa.Text, nullable=True),
    sa.Column("character_draft_at", sa.String, nullable=True),
)

# 角色库：属于一套规则书的角色（一整套卡），和局分开存；密码是 scrypt 哈希，没设是 None
character = sa.Table(
    "character",
    metadata,
    sa.Column("id", sa.String, primary_key=True),
    sa.Column("rulepack_id", sa.String, nullable=False, index=True),
    sa.Column("name", sa.String, nullable=False),
    sa.Column("summary", sa.Text, nullable=False, default=""),
    sa.Column("sheets", sa.Text, nullable=False),
    sa.Column("password_hash", sa.String, nullable=True),
    sa.Column("created_by", sa.String, nullable=False, default=""),
    sa.Column("created_at", sa.String, nullable=False),
    sa.Column("updated_at", sa.String, nullable=False),
)

# 审核通过过的角色：校验和（规则书版本、剧本公开部分、身份、整套卡）-> 当时的审核意见。
# 不分局：重开一局交一模一样的卡就直接通过，不再让 KP 审一遍
approved_character = sa.Table(
    "approved_character",
    metadata,
    sa.Column("checksum", sa.String, primary_key=True),
    sa.Column("comments", sa.Text, nullable=False, default=""),
    sa.Column("created_at", sa.String, nullable=False),
)

round_ = sa.Table(
    "round",
    metadata,
    sa.Column("game_id", sa.String, sa.ForeignKey("game.id"), primary_key=True),
    sa.Column("no", sa.Integer, primary_key=True),
    sa.Column("status", sa.String, nullable=False),
    sa.Column("started_second", sa.Integer, nullable=False),
    sa.Column("ended_second", sa.Integer, nullable=True),
    sa.Column("forced", sa.Boolean, nullable=False, default=False),
    sa.Column("submitted", sa.Text, nullable=False, default="[]"),
    sa.Column("draft", sa.Text, nullable=True),
    sa.Column("discarded", sa.Text, nullable=False, default="[]"),
    sa.Column("snapshot", sa.Text, nullable=True),
)


# 存档：一局在某一刻的全部内容。列出来要看的几项单独成列，内容整个是一份 JSON（data）
game_save = sa.Table(
    "game_save",
    metadata,
    sa.Column("id", sa.String, primary_key=True),
    sa.Column("name", sa.String, nullable=False),
    sa.Column("created_at", sa.String, nullable=False),
    sa.Column("before_load", sa.String, nullable=True),
    sa.Column("source_game_id", sa.String, nullable=False),
    sa.Column("source_game_name", sa.String, nullable=False),
    sa.Column("rulepack_id", sa.String, nullable=False),
    sa.Column("rulepack_version", sa.Integer, nullable=False),
    sa.Column("map_id", sa.String, nullable=True),
    sa.Column("scenario", sa.String, nullable=True),
    sa.Column("status", sa.String, nullable=False),
    sa.Column("current_round", sa.Integer, nullable=False),
    sa.Column("game_seconds", sa.Integer, nullable=False),
    sa.Column("players", sa.Text, nullable=False),
    sa.Column("data", sa.Text, nullable=False),
)


def _save(m: Any) -> SaveInfo:
    return SaveInfo(
        id=m["id"],
        name=m["name"],
        created_at=m["created_at"],
        before_load=m["before_load"],
        source_game_id=m["source_game_id"],
        source_game_name=m["source_game_name"],
        rulepack_id=m["rulepack_id"],
        rulepack_version=m["rulepack_version"],
        map_id=m["map_id"],
        scenario=m["scenario"],
        status=m["status"],
        current_round=m["current_round"],
        game_seconds=m["game_seconds"],
        players=tuple(SavePlayer.model_validate(p) for p in json.loads(m["players"])),
    )


def _game(m: Any) -> Game:
    return Game(
        id=m["id"],
        name=m["name"],
        status=m["status"],
        rulepack_id=m["rulepack_id"],
        rulepack_version=m["rulepack_version"],
        map_id=m["map_id"],
        scenario_public=m["scenario_public"],
        scenario_kp=m["scenario_kp"],
        settings=GameSettings.model_validate_json(m["settings"]),
        current_round=m["current_round"],
        scenario=m["scenario"],
    )


def _player(m: Any) -> Player:
    return Player(
        id=m["id"],
        game_id=m["game_id"],
        display_name=m["display_name"],
        ui_language=m["ui_language"],
        active=bool(m["active"]),
    )


def _round(m: Any) -> Round:
    return Round(
        game_id=m["game_id"],
        no=m["no"],
        status=m["status"],
        started_second=m["started_second"],
        ended_second=m["ended_second"],
        forced=bool(m["forced"]),
        submitted=tuple(json.loads(m["submitted"])),
        draft=json.loads(m["draft"]) if m["draft"] else None,
        snapshot=json.loads(m["snapshot"]) if m["snapshot"] else None,
    )


class Repo:
    def __init__(self, db: sa.Engine) -> None:
        self.db = db
        metadata.create_all(db)

    # ---- game ----

    def insert_game(self, g: Game, created_at: str) -> None:
        with self.db.begin() as c:
            c.execute(
                game.insert().values(
                    id=g.id,
                    name=g.name,
                    status=g.status,
                    rulepack_id=g.rulepack_id,
                    rulepack_version=g.rulepack_version,
                    map_id=g.map_id,
                    scenario_public=g.scenario_public,
                    scenario_kp=g.scenario_kp,
                    settings=g.settings.model_dump_json(),
                    current_round=g.current_round,
                    created_at=created_at,
                    scenario=g.scenario,
                )
            )

    def get_game(self, game_id: str) -> Game:
        with self.db.connect() as c:
            row = c.execute(sa.select(game).where(game.c.id == game_id)).first()
        if row is None:
            raise NotFound("game.not_found", game_id=game_id)
        return _game(row._mapping)  # pyright: ignore[reportPrivateUsage]

    def list_games(self) -> list[Game]:
        with self.db.connect() as c:
            rows = c.execute(sa.select(game).order_by(game.c.created_at)).all()
        return [_game(r._mapping) for r in rows]  # pyright: ignore[reportPrivateUsage]

    def update_game(self, game_id: str, **values: Any) -> None:
        if "settings" in values and isinstance(values["settings"], GameSettings):
            values["settings"] = values["settings"].model_dump_json()
        with self.db.begin() as c:
            c.execute(game.update().where(game.c.id == game_id).values(**values))

    def delete_rounds(self, game_id: str) -> None:
        with self.db.begin() as c:
            c.execute(round_.delete().where(round_.c.game_id == game_id))

    def delete_game(self, game_id: str) -> None:
        """删掉一局和它的回合、玩家（事件、代号、记事由各自的模块删）。"""
        with self.db.begin() as c:
            c.execute(round_.delete().where(round_.c.game_id == game_id))
            c.execute(player.delete().where(player.c.game_id == game_id))
            c.execute(game.delete().where(game.c.id == game_id))

    def games_using(self, pack_id: str, version: int) -> list[str]:
        with self.db.connect() as c:
            rows = c.execute(
                sa.select(game.c.id).where(
                    game.c.rulepack_id == pack_id, game.c.rulepack_version == version
                )
            ).all()
        return [r[0] for r in rows]

    # ---- player ----

    def insert_player(self, p: Player, token_hash: str, created_at: str) -> None:
        with self.db.begin() as c:
            c.execute(
                player.insert().values(
                    id=p.id,
                    game_id=p.game_id,
                    display_name=p.display_name,
                    token_hash=token_hash,
                    ui_language=p.ui_language,
                    active=p.active,
                    created_at=created_at,
                )
            )

    def get_player(self, player_id: str) -> Player:
        with self.db.connect() as c:
            row = c.execute(sa.select(player).where(player.c.id == player_id)).first()
        if row is None:
            raise NotFound("player.not_found", player_id=player_id)
        return _player(row._mapping)  # pyright: ignore[reportPrivateUsage]

    def player_by_token_hash(self, token_hash: str) -> Player | None:
        with self.db.connect() as c:
            row = c.execute(sa.select(player).where(player.c.token_hash == token_hash)).first()
        return _player(row._mapping) if row is not None else None  # pyright: ignore[reportPrivateUsage]

    def players(self, game_id: str) -> list[Player]:
        with self.db.connect() as c:
            rows = c.execute(
                sa.select(player)
                .where(player.c.game_id == game_id)
                .order_by(player.c.created_at, player.c.id)
            ).all()
        return [_player(r._mapping) for r in rows]  # pyright: ignore[reportPrivateUsage]

    def character_draft(self, player_id: str) -> tuple[JsonValue, str] | None:
        with self.db.connect() as c:
            row = c.execute(
                sa.select(player.c.character_draft, player.c.character_draft_at).where(
                    player.c.id == player_id
                )
            ).first()
        if row is None or row[0] is None:
            return None
        return json.loads(row[0]), str(row[1])

    def set_character_draft(self, player_id: str, draft: JsonValue | None, at: str | None) -> None:
        body = None if draft is None else json.dumps(draft, ensure_ascii=False)
        self.update_player(player_id, character_draft=body, character_draft_at=at)

    # ---- 审核通过过的角色 ----

    def approval(self, checksum: str) -> str | None:
        """这套卡通过时的审核意见；没通过过是 None。"""
        with self.db.connect() as c:
            row = c.execute(
                sa.select(approved_character.c.comments).where(
                    approved_character.c.checksum == checksum
                )
            ).first()
        return None if row is None else str(row[0])

    def remember_approval(self, checksum: str, comments: str, at: str) -> None:
        with self.db.begin() as c:
            hit = c.execute(
                sa.select(approved_character.c.checksum).where(
                    approved_character.c.checksum == checksum
                )
            ).first()
            if hit is None:
                c.execute(
                    approved_character.insert().values(
                        checksum=checksum, comments=comments, created_at=at
                    )
                )

    # ---- 角色库 ----

    def insert_character(self, values: dict[str, Any]) -> None:
        with self.db.begin() as c:
            c.execute(character.insert().values(**values))

    def update_character(self, char_id: str, **values: Any) -> None:
        with self.db.begin() as c:
            c.execute(character.update().where(character.c.id == char_id).values(**values))

    def delete_character(self, char_id: str) -> None:
        with self.db.begin() as c:
            c.execute(character.delete().where(character.c.id == char_id))

    def library_rows(self, rulepack_id: str) -> list[dict[str, Any]]:
        with self.db.connect() as c:
            rows = c.execute(
                sa.select(character)
                .where(character.c.rulepack_id == rulepack_id)
                .order_by(character.c.updated_at.desc())
            ).mappings()
            return [dict(r) for r in rows]

    def library_row(self, char_id: str) -> dict[str, Any]:
        with self.db.connect() as c:
            row = (
                c.execute(sa.select(character).where(character.c.id == char_id)).mappings().first()
            )
        if row is None:
            raise NotFound("library.not_found", id=char_id)
        return dict(row)

    def update_player(self, player_id: str, **values: Any) -> None:
        with self.db.begin() as c:
            c.execute(player.update().where(player.c.id == player_id).values(**values))

    # ---- round ----

    def insert_round(self, r: Round) -> None:
        with self.db.begin() as c:
            c.execute(
                round_.insert().values(
                    game_id=r.game_id,
                    no=r.no,
                    status=r.status,
                    started_second=r.started_second,
                    ended_second=r.ended_second,
                    forced=r.forced,
                    submitted=json.dumps(list(r.submitted)),
                    draft=None,
                    discarded="[]",
                    snapshot=None,
                )
            )

    def get_round(self, game_id: str, no: int) -> Round:
        with self.db.connect() as c:
            row = c.execute(
                sa.select(round_).where(round_.c.game_id == game_id, round_.c.no == no)
            ).first()
        if row is None:
            raise NotFound("round.not_found", game_id=game_id, no=no)
        return _round(row._mapping)  # pyright: ignore[reportPrivateUsage]

    def rounds(self, game_id: str) -> list[Round]:
        with self.db.connect() as c:
            rows = c.execute(
                sa.select(round_).where(round_.c.game_id == game_id).order_by(round_.c.no)
            ).all()
        return [_round(r._mapping) for r in rows]  # pyright: ignore[reportPrivateUsage]

    def rounds_in(self, status: str) -> list[Round]:
        with self.db.connect() as c:
            rows = c.execute(sa.select(round_).where(round_.c.status == status)).all()
        return [_round(r._mapping) for r in rows]  # pyright: ignore[reportPrivateUsage]

    def update_round(self, game_id: str, no: int, **values: Any) -> None:
        for key in ("draft", "snapshot"):
            if key in values and values[key] is not None:
                values[key] = json.dumps(values[key], ensure_ascii=False, sort_keys=True)
        if "submitted" in values:
            values["submitted"] = json.dumps(list(values["submitted"]))
        with self.db.begin() as c:
            c.execute(
                round_.update()
                .where(round_.c.game_id == game_id, round_.c.no == no)
                .values(**values)
            )

    def discard_draft(self, game_id: str, no: int, draft: JsonValue) -> None:
        with self.db.begin() as c:
            row = c.execute(
                sa.select(round_.c.discarded).where(round_.c.game_id == game_id, round_.c.no == no)
            ).first()
            old: list[JsonValue] = json.loads(row[0]) if row else []
            old.append(draft)
            c.execute(
                round_.update()
                .where(round_.c.game_id == game_id, round_.c.no == no)
                .values(discarded=json.dumps(old, ensure_ascii=False), draft=None)
            )

    # ---- 存档：一局的回合、玩家原样导出和写回 ----

    def round_rows(self, game_id: str) -> list[dict[str, Any]]:
        with self.db.connect() as c:
            rows = c.execute(
                sa.select(round_).where(round_.c.game_id == game_id).order_by(round_.c.no)
            ).mappings()
            return [{k: v for k, v in r.items() if k != "game_id"} for r in rows]

    def restore_rounds(self, game_id: str, rows: list[dict[str, Any]]) -> None:
        with self.db.begin() as c:
            c.execute(round_.delete().where(round_.c.game_id == game_id))
            if rows:
                c.execute(round_.insert(), [{**r, "game_id": game_id} for r in rows])

    def player_rows(self, game_id: str) -> list[dict[str, Any]]:
        """玩家原样（不含 token 哈希：存档里不放能登录的东西）。"""
        with self.db.connect() as c:
            rows = c.execute(
                sa.select(player)
                .where(player.c.game_id == game_id)
                .order_by(player.c.created_at, player.c.id)
            ).mappings()
            return [{k: v for k, v in r.items() if k != "token_hash"} for r in rows]

    def insert_player_row(self, row: dict[str, Any], token_hash: str) -> None:
        with self.db.begin() as c:
            c.execute(player.insert().values(**row, token_hash=token_hash))

    def insert_save(self, info: SaveInfo, data: str) -> None:
        with self.db.begin() as c:
            c.execute(
                game_save.insert().values(
                    **info.model_dump(exclude={"players"}),
                    players=json.dumps([p.model_dump() for p in info.players], ensure_ascii=False),
                    data=data,
                )
            )

    def saves(self) -> list[SaveInfo]:
        cols = [x for x in game_save.c if x.name != "data"]
        with self.db.connect() as c:
            rows = c.execute(sa.select(*cols).order_by(game_save.c.created_at.desc())).mappings()
            return [_save(r) for r in rows]

    def save_info(self, save_id: str) -> SaveInfo:
        cols = [x for x in game_save.c if x.name != "data"]
        with self.db.connect() as c:
            row = c.execute(sa.select(*cols).where(game_save.c.id == save_id)).mappings().first()
        if row is None:
            raise NotFound("save.not_found", id=save_id)
        return _save(row)

    def save_data(self, save_id: str) -> str:
        with self.db.connect() as c:
            row = c.execute(sa.select(game_save.c.data).where(game_save.c.id == save_id)).first()
        if row is None:
            raise NotFound("save.not_found", id=save_id)
        return str(row[0])

    def delete_save(self, save_id: str) -> None:
        with self.db.begin() as c:
            c.execute(game_save.delete().where(game_save.c.id == save_id))

    def saves_using(self, pack_id: str, version: int) -> list[str]:
        with self.db.connect() as c:
            rows = c.execute(
                sa.select(game_save.c.name).where(
                    game_save.c.rulepack_id == pack_id, game_save.c.rulepack_version == version
                )
            ).all()
        return [r[0] for r in rows]
