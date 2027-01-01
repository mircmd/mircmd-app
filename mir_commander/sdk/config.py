import abc
import logging
import threading
from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, Field, PrivateAttr

from mir_commander.errors import ConfigError

logger = logging.getLogger(__name__)


class BaseConfig(BaseModel, abc.ABC):
    path: None | Path = Field(default=None, exclude=True)
    _lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)

    @classmethod
    def load(cls, path: Path) -> Self:
        logger.debug(f"Loading config from {path} ...")
        if not path.exists():
            logger.debug("File does not exist. Loading defaults ...")
            return cls(path=path)

        if path.is_dir():
            raise ConfigError(f"Trying to load directory: {path}")

        with path.open("r", encoding="utf-8") as f:
            data = f.read()

        if not data:
            return cls(path=path)

        try:
            parsed_data = yaml.load(data, Loader=yaml.CLoader)
        except yaml.YAMLError:
            raise ConfigError(f"Invalid YAML format: {path}")

        return cls.model_validate(parsed_data | {"path": path}, strict=True)

    def dump(self) -> None:
        logger.debug(f"Dumping config to {self.path} ...")
        if self.path is None:
            logger.debug("No path has been set")
            return

        with self._lock:
            try:
                if not self.path.exists():
                    self.path.parent.mkdir(parents=True, exist_ok=True)

                data = self.model_dump(mode="json", exclude_defaults=True)
                raw_data = yaml.dump(data, Dumper=yaml.CDumper, allow_unicode=True)

                with self.path.open("w", encoding="utf-8") as f:
                    f.write(raw_data)
            except Exception:
                logger.exception("Failed to dump config to %s", self.path)
