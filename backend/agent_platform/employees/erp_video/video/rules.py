"""摄影生成的判定规则：时长、比例、重试上限、授权与防重。"""

SCENES = 9
MIN_SCENE_SECONDS = 5
MIN_TOTAL_SECONDS = 45
DEFAULT_RATIO = "16:9"
MAX_FRAME_REPAIRS = 2
MAX_CLIP_ATTEMPTS = 3
MAX_TILED_SCENES = 3  # 最多 3 镜平铺/静物（30%）
MIN_MODEL_SCENES = SCENES - MAX_TILED_SCENES  # 其余 6 镜必须是真人穿着/使用

STAGES = ("EVIDENCE", "STORYBOARD", "FRAMES", "SUBMITTED", "CLIPS", "PACKAGED", "REPORTED")

REQUIRED_KEYS = ("start", "action", "camera", "end")


def valid_scene(scene):
    """单镜四项文案非空、镜号在 1–9、时长不小于下限、明确是否模特镜。"""
    if not isinstance(scene, dict):
        return False
    number = scene.get("scene")
    if not isinstance(number, int) or not 1 <= number <= SCENES:
        return False
    for key in REQUIRED_KEYS:
        value = scene.get(key)
        if not isinstance(value, str) or not value.strip():
            return False
    if not isinstance(scene.get("model"), bool):
        return False
    seconds = scene.get("seconds")
    return isinstance(seconds, int) and seconds >= MIN_SCENE_SECONDS


def model_count(scenes):
    return sum(1 for scene in scenes if scene.get("model") is True)


def valid_storyboard(scenes):
    """九镜齐全且镜号 1–9 各一次、每镜合格、总时长达到下限、模特镜占比达标。"""
    if not isinstance(scenes, list) or len(scenes) != SCENES:
        return False
    if not all(valid_scene(scene) for scene in scenes):
        return False
    if sorted(scene["scene"] for scene in scenes) != list(range(1, SCENES + 1)):
        return False
    if sum(scene["seconds"] for scene in scenes) < MIN_TOTAL_SECONDS:
        return False
    if model_count(scenes) < MIN_MODEL_SCENES:
        return False
    if tiled_count(scenes) > MAX_TILED_SCENES:
        return False
    return not any(scene["model"] and scene.get("tiled") is True for scene in scenes)


def tiled_count(scenes):
    return sum(1 for scene in scenes if scene.get("tiled") is True)
