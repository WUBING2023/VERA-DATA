"""Serve Nexus against deployment-registered data sources and semantic standards."""

import argparse
import os
from pathlib import Path
from typing import Literal

import uvicorn
from pydantic import Field, ValidationError, model_validator

from .api import Actor, Settings, create_app
from .autonomy_contracts import AutonomyConfig, Database
from .contracts import MAX_SOURCES, Contract, Name, Source, SourceLimits, Standard
from .dataset_builder import DatasetBuilderConfig
from .model import ChatModel
from .profiling import ProfilingError, WhiteRabbitProfiler
from .harness.workspace_web import Registration, mount


class SourceRegistration(Source):
    location: str | None = None
    location_env: Name | None = None


class ActorRegistration(Contract):
    name: Name
    role: Literal["requester", "reviewer", "approver"]
    purposes: tuple[Name, ...] = ()


class DatabaseRegistration(Database):
    location: str | None = None
    location_env: Name | None = None


class AutonomyRegistration(AutonomyConfig):
    databases: tuple[DatabaseRegistration, ...] = Field(default=(), max_length=16)


class Registry(Contract):
    sources: tuple[SourceRegistration, ...] = ()
    standards: tuple[Standard, ...] = ()
    actors: dict[Name, ActorRegistration] = Field(min_length=1)
    default_sources: tuple[Name, ...] = Field(default=(), max_length=MAX_SOURCES)
    default_purpose: Name
    source_limits: SourceLimits = Field(default_factory=SourceLimits)
    autonomy: AutonomyRegistration | None = None
    dataset_builder: DatasetBuilderConfig | None = None
    local_workspaces: tuple[Registration,...] = Field(default=(),max_length=16)

    @model_validator(mode="after")
    def minimum_registration(self):
        if self.dataset_builder is not None and self.autonomy is None:
            raise ValueError("自然语言数据集需要启用组织语义目录。")
        if (self.autonomy is None and not (self.local_workspaces and not self.sources and
                not self.default_sources and not self.standards) and (len(self.default_sources)<2 or not self.standards)):
            raise ValueError("旧版运行需要两个默认来源及至少一个登记标准。")
        if self.autonomy and not self.sources and not self.autonomy.databases:
            raise ValueError("自主运行需要登记至少一个来源或数据库。")
        return self


def autonomy_config(registration: AutonomyRegistration | None, registry_path: Path) -> AutonomyConfig | None:
    if registration is None:
        return None
    databases = []
    for database in registration.databases:
        if bool(database.location) == bool(database.location_env):
            raise ValueError(f"数据库 {database.id} 必须指定 location 或 location_env。")
        location = os.environ.get(database.location_env) if database.location_env else database.location
        if not location:
            raise ValueError(f"尚未设置数据库 {database.id} 的连接地址。")
        if database.connector == "sqlite":
            location = str((registry_path.parent / location).resolve())
        databases.append(Database(id=database.id, connector=database.connector, location=location,
                                  database_schema=database.database_schema))
    return AutonomyConfig.model_validate({**registration.model_dump(exclude={"databases"}), "databases": databases})


def read_settings(registry_path: Path, state: Path, white_rabbit_home: Path | None = None) -> Settings:
    registry = Registry.model_validate_json(registry_path.read_text(encoding="utf-8-sig"))
    sources = []
    for registration in registry.sources:
        if bool(registration.location) == bool(registration.location_env):
            raise ValueError(f"数据源 {registration.id} 须指定一个 location 或 location_env。")
        location = os.environ.get(registration.location_env) if registration.location_env else registration.location
        if not location:
            raise ValueError(f"尚未设置数据源 {registration.id} 的地址环境变量。")
        if registration.connector not in {"postgresql", "http-json"}:
            location = str((registry_path.parent / location).resolve())
        source = registration.model_dump(exclude={"location", "location_env"})
        sources.append(Source.model_validate({**source, "location": location}))

    defaults = set(registry.default_sources)
    if len(defaults) != len(registry.default_sources) or not defaults.issubset({item.id for item in sources}):
        raise ValueError("默认来源必须是互不重复的已登记来源。")
    actors = {}
    for env, registration in registry.actors.items():
        token = os.environ.get(env)
        if not token or token in actors:
            raise ValueError(f"请为 {env} 设置独立的访问令牌。")
        actors[token] = Actor(registration.name, registration.role, registration.purposes)

    profiler = WhiteRabbitProfiler(white_rabbit_home, state.parent / ".profile-scratch") if white_rabbit_home else None
    return Settings(state, tuple(sources), registry.standards, actors, registry.default_sources,
                    registry.default_purpose, ChatModel.from_env(), profiler=profiler, source_limits=registry.source_limits,
                    autonomy=autonomy_config(registry.autonomy, registry_path), dataset_builder=registry.dataset_builder,
                    local_workspaces=tuple(mount(registry_path.parent,s) for s in registry.local_workspaces))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--whiterabbit-home", type=Path)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    try:
        app = create_app(read_settings(args.registry, args.state, args.whiterabbit_home))
    except ValidationError:
        # Validation errors can include source locations supplied in the registry.
        parser.error("来源、标准或角色登记格式有误，请检查配置中的字段和类型。")
    except (OSError, ValueError, ProfilingError) as error:
        parser.error(str(error))
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, ws="none")


if __name__ == "__main__":
    main()
