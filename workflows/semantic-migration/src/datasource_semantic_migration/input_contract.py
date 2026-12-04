from __future__ import annotations

from dataclasses import dataclass

from .config import validate_volume_path


@dataclass(frozen=True)
class InputContract:
    """Where a proposal reads its Tableau files and table mapping.

    Either one input folder that holds ``datasources/`` and ``mappings/``, or a datasource folder and a
    mapping file or folder given separately. ``input_volume_path`` identifies the input, so a newer proposal
    for the same input supersedes older ones: it is the input folder, or the datasource folder when the
    paths are separate.
    """

    input_volume_path: str
    datasources_path: str
    mappings_path: str

    @classmethod
    def create(
        cls,
        input_volume_path: str = "",
        *,
        datasources_path: str = "",
        mappings_path: str = "",
    ) -> "InputContract":
        if datasources_path.strip() or mappings_path.strip():
            if input_volume_path.strip():
                raise ValueError("Pass input_volume_path, or datasources_path with mappings_path, not both")
            if not (datasources_path.strip() and mappings_path.strip()):
                raise ValueError("datasources_path and mappings_path must be given together")
            datasources = validate_volume_path(datasources_path.strip(), "datasources_path")
            return cls(
                input_volume_path=datasources,
                datasources_path=datasources,
                mappings_path=validate_volume_path(mappings_path.strip(), "mappings_path"),
            )
        root = validate_volume_path(input_volume_path.strip(), "input_volume_path")
        return cls(input_volume_path=root, datasources_path=f"{root}/datasources", mappings_path=f"{root}/mappings")

    def as_dict(self) -> dict[str, str]:
        return {
            "input_volume_path": self.input_volume_path,
            "datasources_path": self.datasources_path,
            "mappings_path": self.mappings_path,
        }
