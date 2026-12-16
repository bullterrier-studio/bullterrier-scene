"""The cache's one promise: it skips work and changes no result. The oracle is the cold render: a scene made afresh (so
it shares no cache with anything) drawn once. Every address of every example scene is changed on a scene whose cache has
been used, and the picture must look the same as the cold scene's; a key that lacks an input fails for that address.
The inputs that are no address (the size, a swapped picture, two threads) and two animations' values follow.
"""

import importlib.util
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import numpy as np
import numpy.typing as npt
import pytest

from bullterrier_scene import InvalidError, Parameter, Scene


def _example_scenes() -> ModuleType:
    spec = importlib.util.spec_from_file_location("example_scenes", Path(__file__).with_name("example_scenes.py"))
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


examples = _example_scenes()
ALL_SCENES: dict[str, Callable[[], Scene]] = examples.ALL_SCENES
photo, matte, load = examples.photo, examples.matte, examples.load

SIZE = 32


def cold(scene: Scene) -> Scene:
    """The same layers in a scene made afresh: it shares no cache with `scene` or anything made from it."""
    return Scene(scene.width, scene.height).add(*scene.layers)


def filled(scene: Scene) -> Scene:
    """`scene` with each hole (a picture or a map not given) filled, so that it can be drawn."""
    holes = {
        address: matte(24, 32) if ".map." in address else photo(24, 32)
        for address, parameter in scene.parameters().items()
        if parameter.kind == "picture" and parameter.value is None
    }
    return scene.with_values(holes)


def drawn(scene: Scene, size: int = SIZE) -> npt.NDArray[np.float32] | tuple[str, str]:
    """The picture, or the refusal: a cold and a used scene must refuse alike."""
    try:
        return scene.render(size)
    except InvalidError as error:
        return ("InvalidError", str(error))


def agree(
    left: npt.NDArray[np.float32] | tuple[str, str],
    right: npt.NDArray[np.float32] | tuple[str, str],
    same_look: Callable[..., bool],
) -> bool:
    """Both refused alike, or both pictures look the same."""
    if isinstance(left, tuple) or isinstance(right, tuple):
        return isinstance(left, tuple) and isinstance(right, tuple) and left == right
    return same_look(left, right)


def another(parameter: Parameter) -> object:
    """A valid value of `parameter` that is not the one it holds."""
    value, low, high = parameter.value, parameter.min, parameter.max
    match parameter.kind:
        case "bool":
            return not value
        case "choice":
            return next(name for name in parameter.choices or () if name != value)
        case "color":
            return "#13a7c5" if value != "#13a7c5" else "#c5a713"
        case "text":
            return f"{value}x"
        case "picture":
            held = np.asarray(value)
            return (1 - held) if held.ndim == 2 else np.clip(held * 0.5 + 0.3, 0, 1).astype(np.float32)
        case "int" | "float":
            assert isinstance(value, (int, float))
            assert low is not None
            assert high is not None
            if parameter.unit == "ratio":
                return min(max(value * 1.37, low), high) if value * 1.37 != value else value + 1
            step = 0.17 * (high - low) if high - low <= 360 else 7.5
            candidate = value + step if value + step <= high else value - step
            return round(candidate) if parameter.kind == "int" else candidate
    raise AssertionError(parameter.kind)


@pytest.mark.parametrize("name", list(ALL_SCENES))
def test_every_parameter_changed_on_a_used_scene_draws_what_a_cold_scene_draws(name, same_look):
    used = filled(ALL_SCENES[name]())
    base = drawn(used)
    assert agree(base, drawn(cold(used)), same_look=same_look)
    mismatched = []
    tried = seen = 0
    for address, parameter in used.parameters().items():
        if parameter.value is None:
            continue
        values = {address: another(parameter)}
        # the used scene has drawn the scene and every change before this one, and shares its cache with what it makes
        warm = drawn(used.with_values(values))
        seen += not agree(warm, base, same_look=same_look)
        if not agree(warm, drawn(cold(used).with_values(values)), same_look=same_look):
            mismatched.append(address)
        tried += 1
    assert mismatched == []
    # the oracle sees only what shows: a scene whose changes mostly do not show would prove nothing
    assert seen * 8 >= tried, f"{seen} of {tried} changes changed the picture"


@pytest.mark.parametrize("name", ["mill", "composed_world_style", "poster_style"])
def test_a_scene_drawn_at_one_size_then_another_then_the_first_again_draws_what_cold_scenes_draw(name, same_look):
    used = ALL_SCENES[name]()
    for size in (24, 56, 24, 56, 31):
        assert agree(drawn(used, size), drawn(ALL_SCENES[name](), size), same_look=same_look), size


def test_a_swapped_picture_and_a_swapped_map_draw_what_a_cold_scene_draws(same_look):
    used = ALL_SCENES["poster_style"]()
    drawn(used)
    for n in range(3):
        values = {
            "photo.picture": photo(120, 90) * (0.9 - 0.2 * n),
            "photo.map.subject": matte(120, 90) * (1 - 0.3 * n),
        }
        assert agree(
            drawn(used.with_values(values)),
            drawn(ALL_SCENES["poster_style"]().with_values(values)),
            same_look=same_look,
        )
    # the same pixels in another array are the same picture
    again = {"photo.picture": photo(120, 90) * 0.9}
    assert agree(
        drawn(used.with_values(again)), drawn(ALL_SCENES["poster_style"]().with_values(again)), same_look=same_look
    )


def test_scenes_that_share_a_cache_drawn_by_two_threads_draw_what_cold_scenes_draw(same_look):
    base = ALL_SCENES["mill"]()
    frames = [base.with_values({"logo.scale": 1 + n / 20, "logo_glow.opacity": n / 8}) for n in range(8)]
    expected = [
        drawn(ALL_SCENES["mill"]().with_values({"logo.scale": 1 + n / 20, "logo_glow.opacity": n / 8}))
        for n in range(8)
    ]
    got: list[list[tuple[int, npt.NDArray[np.float32] | tuple[str, str]]]] = [[], []]

    def work(which: int) -> None:
        for n in [*range(8), *reversed(range(8))] if which else range(8):
            got[which].append((n, drawn(frames[n])))

    threads = [threading.Thread(target=work, args=(which,)) for which in (0, 1)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert all(agree(picture, expected[n], same_look=same_look) for drawn_by_one in got for n, picture in drawn_by_one)


def test_the_mill_frames_of_an_animation_through_one_cache_draw_what_cold_frames_draw(same_look):
    module = load("mill")
    used = ALL_SCENES["mill"]()
    for n in range(12):
        t = n / 11
        values = module.frame_values(
            t, abs(1 - 2 * t), t**2, min(1.0, 2 * t), max(0.0, min(1.0, 3 * t - 1.0)), [t, t * 0.6, t * 0.3, 0]
        )
        assert agree(
            drawn(used.with_values(values)), drawn(ALL_SCENES["mill"]().with_values(values)), same_look=same_look
        ), n


def test_the_dog_sways_and_the_burst_pulses_through_one_cache_as_cold_scenes_would_draw(same_look):
    """The loop of the wow poster: a looked picture that bobs and turns, a drawing that pulses, a group that swells."""
    used = ALL_SCENES["composed_world_style"]()
    for n in range(10):
        values = {"dog.dy": 30 + 3.0 * np.sin(n), "dog.rotate": 1.4 * np.sin(n / 3), "sun.scale": 1 + 0.035 * (n % 4)}
        assert agree(
            drawn(used.with_values(values)),
            drawn(ALL_SCENES["composed_world_style"]().with_values(values)),
            same_look=same_look,
        ), n


# a child process draws FRAMES distinct frames (a look value each) of one scene and prints how far its peak memory grew
# over the first frame; `ru_maxrss` is bytes on macOS and kilobytes elsewhere
_PEAK_GROWTH = """
import resource, sys
import numpy as np
from bullterrier_scene import Layer, Scene

budget = None if sys.argv[1] == "default" else int(sys.argv[1])
peak = lambda: resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)
side = 1000
scene = Scene(side, side).add(
    Layer.picture(np.full((side, side, 3), 0.5, np.float32)).named("photo")
    .look({"steps": [{"effect": "grade", "params": {"contrast": 1.0}}]})
)
if budget is not None:
    scene = scene.with_cache_budget(budget)
scene.render(side)
before = peak()
for frame in range(1, 41):
    scene.with_values({"photo.look.grade.contrast": 1.0 + frame / 100}).render(side)
print(peak() - before)
"""
MiB = 1 << 20


def peak_growth(budget: int | str) -> int:
    done = subprocess.run(
        [sys.executable, "-I", "-c", _PEAK_GROWTH, str(budget)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=300,
    )
    return int(done.stdout)


def test_a_small_cache_budget_keeps_the_peak_memory_of_many_distinct_frames_near_it():
    budget = 64 * MiB
    bounded, unbounded = peak_growth(budget), peak_growth("default")
    assert unbounded > 8 * budget  # the frames overflow the budget by far, so the bound is what holds the peak down
    assert bounded < 2 * budget, (bounded / MiB, unbounded / MiB)


@pytest.mark.parametrize("name", list(ALL_SCENES))
@pytest.mark.parametrize("budget", [0, 1, 1 << 20])
def test_a_cache_budget_changes_no_picture(name, budget, same_look):
    scene = filled(ALL_SCENES[name]())
    assert same_look(scene.with_cache_budget(budget).render(SIZE), cold(scene).render(SIZE))
