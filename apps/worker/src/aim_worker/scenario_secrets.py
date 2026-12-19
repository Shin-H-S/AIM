"""시나리오 fill 값의 {{secret:NAME}} 참조를 실제 값으로 바꾼다.

비밀값은 프로젝트마다 따로 등록한다. 시나리오는 자기 프로젝트에 등록된 값만 쓸 수 있고,
같은 이름이라도 프로젝트가 다르면 다른 값이다.
"""

import os
import re
from pathlib import Path
from uuid import UUID

from aim_api.config import get_settings
from aim_api.schemas.scenario import SECRET_REFERENCE_PATTERN

SECRET_ENV_PREFIX = "SCENARIO_SECRET_"
MASKED_VALUE = "[masked]"


class ScenarioSecretError(RuntimeError):
    """시크릿 참조를 해석할 수 없을 때 — 메시지에 시크릿 값은 절대 넣지 않는다."""


class ScenarioSecrets:
    """시나리오 실행 한 번이 쓰는 비밀값. 그 시나리오의 프로젝트에 등록된 것만 푼다.

    어느 프로젝트의 것도 아닌 실행(저장하지 않은 초안을 돌려 볼 때)은 project_id가 None이고,
    참조를 하나도 풀지 못한다.
    """

    def __init__(self, project_id: UUID | None) -> None:
        self._project_id = project_id
        self._resolved_values: set[str] = set()

    def resolve_references(self, value: str) -> str:
        """value의 {{secret:NAME}} 참조를 실제 값으로 바꾼다.

        등록되지 않은 이름이면 조용히 빈 값을 넣는 대신 스텝을 실패시켜 원인이 바로 보이게
        한다. 그 이름이 다른 프로젝트에 등록돼 있어도 문구는 같다.
        """

        def replace(match: re.Match[str]) -> str:
            name = match.group(1)
            resolved = self._lookup(name)
            if resolved is None:
                raise ScenarioSecretError(
                    f"Scenario secret {name} is not configured for this project."
                )
            self._resolved_values.add(resolved)
            return resolved

        return SECRET_REFERENCE_PATTERN.sub(replace, value)

    def mask(self, text: str) -> str:
        """이 실행이 푼 값이 text에 그대로, 또는 URL 인코딩된 꼴로 나타난 자리를 가린다.

        값끼리 겹쳐 나타나도 조각이 남지 않도록, 가릴 글자를 먼저 모두 표시한 뒤에 바꾼다.
        """
        if not self._resolved_values:
            return text

        is_hidden = [False] * len(text)
        for value in self._resolved_values:
            for found in _written_forms_of(value).finditer(text):
                start, end = found.span(1)
                is_hidden[start:end] = [True] * (end - start)

        masked: list[str] = []
        for index, character in enumerate(text):
            if not is_hidden[index]:
                masked.append(character)
            elif index == 0 or not is_hidden[index - 1]:
                masked.append(MASKED_VALUE)
        return "".join(masked)

    def _lookup(self, name: str) -> str | None:
        if self._project_id is None:
            return None

        # 환경 변수 이름에는 하이픈을 쓸 수 없어서 id를 하이픈 없는 대문자로 적는다.
        env_value = os.environ.get(f"{SECRET_ENV_PREFIX}{self._project_id.hex.upper()}_{name}")
        if env_value:
            return env_value

        return _lookup_in_secrets_file(f"{self._project_id}.{name}")


def _written_forms_of(value: str) -> re.Pattern[str]:
    """value가 그대로, 또는 일부나 전부가 URL 인코딩된 꼴로 적힌 자리를 찾는 패턴.

    요청 주소에 실린 값은 대개 인코딩돼 있다("@"는 "%40", 폼에서는 공백이 "+").
    """

    def written_forms(character: str) -> str:
        encoded = "".join(
            f"%(?i:{byte:02x})" for byte in character.encode("utf-8", "surrogatepass")
        )
        forms = [re.escape(character), encoded]
        if character == " ":
            forms.append(r"\+")
        return f"(?:{'|'.join(forms)})"

    # 값이 자기 자신과 겹쳐 나타난 자리("1212"가 "121212"에)도 모두 찾도록, 글자를 소비하지
    # 않는 전방 탐색 안에서 찾는다.
    return re.compile(f"(?=({''.join(written_forms(character) for character in value)}))")


def _lookup_in_secrets_file(key: str) -> str | None:
    """settings.scenario_secrets_file(KEY=VALUE 형식)에서 key와 똑같은 키의 값을 찾는다."""
    secrets_file = get_settings().scenario_secrets_file
    if not secrets_file:
        return None

    path = Path(secrets_file)

    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return None

    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue

        line_key, _, value = stripped.partition("=")
        if line_key.strip() == key:
            return value.strip() or None

    return None
