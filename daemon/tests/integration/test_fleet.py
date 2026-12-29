import asyncio

import pytest

from pi_connect.registry import Registry
from pi_connect.state import State
from pi_connect.wire import part

from .helpers import FakePi, Machine, _is, eventually, pair


async def test_a_laptop_pairs_with_devbox_and_drives_its_sessions(machines):
    laptop = await machines("laptop", device=True)
    devbox = await machines("devbox")
    seen_laptop, seen_devbox = await pair(laptop, devbox)

    assert seen_laptop[-1] == {"step": "done", "peer": "devbox"}
    assert seen_devbox[-1] == {"step": "done", "peer": "laptop"}
    codes = [e for e in seen_laptop + seen_devbox if e["step"] == "code"]
    assert codes[0]["emoji"] == codes[1]["emoji"]
    assert codes[0]["names"] == ["laptop", "devbox"]
    assert codes[1]["names"] == ["devbox", "laptop"]
    assert laptop.state.fleet == devbox.state.fleet

    # devbox handed its group to the laptop and stays a plain member.
    group, fleet = devbox.state.host_group, devbox.state.fleet
    assert group is not None
    assert fleet is not None

    async def roles() -> tuple[str | None, ...]:
        return (
            await laptop.role(group),
            await devbox.role(group),
            await laptop.role(fleet),
            await devbox.role(fleet),
        )

    await eventually(lambda: _is(roles(), ("owner", "member", "owner", "member")))

    # A Pi session on devbox shows on the laptop...
    pi = FakePi()
    devbox.registry.register(pi, {"t": "register", "session": "s1", "name": "fix", "cwd": "/w"})
    devbox.registry.apply("s1", {"t": "entry", "entry": {"key": "a", "kind": "user", "text": "hi"}})
    await eventually(laptop.device.sessions)
    assert laptop.device.sessions()[0]["machine"] == "devbox"
    view = laptop.device.hosts[group]
    await eventually(lambda: view.entries.get("s1"))

    # ...and the laptop drives it.
    await laptop.send_to_host(group, {"t": "prompt", "session": "s1", "text": "run the tests"})
    await eventually(lambda: pi.sent)
    assert pi.sent[-1] == {"t": "prompt", "text": "run the tests", "from": "laptop"}


async def test_codes_that_differ_share_nothing(machines):
    laptop = await machines("laptop", device=True)
    devbox = await machines("devbox")
    seen_laptop, seen_devbox = await pair(laptop, devbox, same=False)
    assert seen_laptop[-1]["step"] == "failed"
    assert seen_devbox[-1]["step"] == "failed"
    assert laptop.state.fleet is None
    assert devbox.state.fleet is None


async def test_two_hosts_cant_pair(machines):
    devbox = await machines("devbox")
    box = await machines("box")
    seen_devbox, _ = await pair(devbox, box)
    assert seen_devbox[-1]["step"] == "failed"
    assert "device" in seen_devbox[-1]["fix"]


async def test_later_members_reach_everything_after_one_pairing_each(machines):
    laptop = await machines("laptop", device=True)
    devbox = await machines("devbox")
    box = await machines("box")
    phone = await machines("phone", device=True)
    await pair(laptop, devbox)
    await pair(box, laptop)  # a new host shows the code, the device joins
    await pair(laptop, phone)  # a new device

    for host in (devbox, box):
        pi = FakePi()
        host.registry.register(pi, {"t": "register", "session": "s1", "name": "x", "cwd": "/w"})

    def machines_seen(device: Machine) -> set[str]:
        return {s["machine"] for s in device.device.sessions()}

    await eventually(lambda: machines_seen(laptop) == {"devbox", "box"})
    await eventually(lambda: machines_seen(phone) == {"devbox", "box"})

    # The phone can drive box, a host it never paired with.
    pi = FakePi()
    box.registry.register(pi, {"t": "register", "session": "s2", "name": "y", "cwd": "/w"})
    group = box.state.host_group
    assert group is not None
    await eventually(lambda: any(s["session"] == "s2" for s in phone.device.sessions()))
    await phone.send_to_host(group, {"t": "abort", "session": "s2"})
    await eventually(lambda: pi.sent)
    assert pi.sent[-1] == {"t": "abort", "from": "phone"}


async def test_removing_a_machine_takes_it_out_everywhere(machines):
    laptop = await machines("laptop", device=True)
    devbox = await machines("devbox")
    box = await machines("box")
    phone = await machines("phone", device=True)
    await pair(laptop, devbox)
    await pair(box, laptop)
    await pair(laptop, phone)
    await eventually(lambda: len(laptop.state.names) == 3)
    box_group = box.state.host_group
    assert box_group in laptop.state.hosts

    # Only devices remove, and nobody removes a group's owner.
    with pytest.raises(PermissionError):
        await devbox.remove(box.identity)
    with pytest.raises(PermissionError, match="owns"):
        await phone.remove(laptop.identity)

    groups = await laptop.remove(laptop.find("box") or "")
    assert len(groups) >= 1
    assert box_group not in laptop.state.hosts
    await eventually(lambda: box.state.fleet is None)
    assert box.state.hosts == {}
    await eventually(lambda: box_group not in phone.state.hosts)
    await eventually(lambda: "box" not in devbox.state.names.values())

    # A machine can also leave on its own.
    devbox_group = devbox.state.host_group
    await devbox.leave_fleet()
    assert devbox.state.fleet is None
    await eventually(lambda: devbox_group not in laptop.state.hosts)


async def test_a_lost_owner_is_left_behind_when_the_fleet_moves(machines):
    laptop = await machines("laptop", device=True)  # pairs everyone: owns every group
    devbox = await machines("devbox")
    box = await machines("box")
    phone = await machines("phone", device=True)
    await pair(laptop, devbox)
    await pair(box, laptop)
    await pair(laptop, phone)
    await eventually(lambda: len(phone.state.hosts) == 3)
    old_fleet = phone.state.fleet
    assert old_fleet is not None
    assert await phone.owned_by(laptop.identity)
    with pytest.raises(PermissionError, match="owns"):
        await phone.remove(laptop.identity)
    old_groups = {devbox.state.host_group, box.state.host_group}

    new_fleet = await phone.migrate(laptop.identity)
    assert phone.state.fleet == new_fleet
    assert phone.state.previous_fleet == old_fleet
    await eventually(lambda: devbox.state.fleet == new_fleet and box.state.fleet == new_fleet)

    # Each host's new group reaches the phone, the old ones are dropped, the laptop is gone.
    def moved() -> bool:
        new_groups = {devbox.state.host_group, box.state.host_group}
        # A host is in the new fleet a moment before its sessions leave the old group.
        return not new_groups & {None, *old_groups} and set(phone.state.hosts) == new_groups

    await eventually(moved)
    assert await phone.role(new_fleet, laptop.identity) is None
    for group in (devbox.state.host_group, box.state.host_group):
        assert group is not None
        assert await phone.role(group, laptop.identity) is None
        await eventually(lambda g=group: _is(phone.role(g), "owner"))  # handed to the phone

    # New sessions reach the phone, and nothing new reaches the laptop.
    pi = FakePi()
    devbox.registry.register(pi, {"t": "register", "session": "s9", "name": "after", "cwd": "/w"})
    await eventually(lambda: any(s["session"] == "s9" for s in phone.device.sessions()))
    # The lost device can't pull anyone back: its own move in the old fleet is ignored.
    rogue = await laptop.node.create_group("fleet", {"invite": "admins"})
    link = await laptop.node.invite(rogue, ttl_secs=600)
    laptop.expect(rogue, devbox.identity)  # it would let devbox in at once
    msg = {"t": "move", "fleet": rogue, "link": link, "for": devbox.identity}
    msg |= {"without": [phone.identity], "devices": [laptop.identity], "by": laptop.identity}
    await laptop.node.ac.group(old_fleet).send([part(msg)])
    await asyncio.sleep(4)
    assert devbox.state.fleet == new_fleet
    await phone.send_to_host(devbox.state.host_group, {"t": "abort", "session": "s9"})  # type: ignore[arg-type]
    await eventually(lambda: pi.sent)
    await asyncio.sleep(1)
    assert not any(s["session"] == "s9" for s in laptop.device.sessions())


async def test_a_move_that_fails_halfway_goes_on_after_a_restart(machines, short_tmp):
    laptop = await machines("laptop", device=True)
    devbox = await machines("devbox")
    phone = await machines("phone", device=True)
    await pair(laptop, devbox)
    await pair(laptop, phone)
    await eventually(lambda: len(phone.state.hosts) == 2)  # devbox's group and the laptop's
    old_group = devbox.state.host_group

    # devbox can't make its new group: it is in the new fleet, its sessions still in the old.
    create = devbox.node.create_group

    async def broken(name, policy):
        if name.startswith("pi@"):
            raise RuntimeError("relay gone")
        return await create(name, policy)

    devbox.node.create_group = broken  # type: ignore[method-assign]
    new_fleet = await phone.migrate(laptop.identity)
    await eventually(lambda: devbox.state.fleet == new_fleet)
    await asyncio.sleep(1)
    assert devbox.state.moving is not None
    assert devbox.state.host_group == old_group  # still served from the old group

    # The daemon restarts: the saved move goes on from where it stopped.
    await devbox.close()
    again = Machine(
        State.load(short_tmp / "devbox"), short_tmp / "devbox", Registry(), flush_secs=0.2
    )
    await again.start()
    try:
        await eventually(lambda: again.state.moving is None)
        assert again.state.host_group not in (None, old_group)
        await eventually(lambda: set(phone.state.hosts) == {again.state.host_group})
        await eventually(lambda: _is(phone.role(again.state.host_group), "owner"))
    finally:
        await again.close()
