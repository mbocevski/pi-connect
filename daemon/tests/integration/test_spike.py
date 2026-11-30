import asyncio

from pi_connect.node import Node


async def eventually(check, secs: float = 20.0):
    async with asyncio.timeout(secs):
        while True:
            result = await check()
            if result:
                return result
            await asyncio.sleep(0.1)


async def test_two_nodes_pair_with_the_emoji_check(nodes):
    a: Node = await nodes("laptop")
    b: Node = await nodes("devbox")
    for n in (a, b):
        asyncio.get_running_loop().create_task(n.serve())
    gid = await a.create_group("pair", {"invite": "admins", "remove": "admins", "floor": "free"})
    url = await a.invite(gid, ttl_secs=600)
    await b.accept(url)
    req = await eventually(lambda: a.join_requests(gid))
    await a.approve(req[0]["request_id"])
    ida, idb = await a.identity(), await b.identity()

    async def b_in():
        groups = await b.ac.groups()
        return [g for g in groups if g["group_id"] == gid]

    await eventually(b_in)
    run_a = await a.sas_start(gid, idb)
    run_b = await b.sas_start(gid, ida)

    async def done(node, run):
        view = await node.sas_run(gid, run["run"])
        return view if view["state"] == "done" else None

    va = await eventually(lambda: done(a, run_a))
    vb = await eventually(lambda: done(b, run_b))
    print(va["sas"], va["labels"], vb["sas"], vb["labels"])
    assert va["sas"] == vb["sas"]
    await a.sas_same(gid, idb, va["run"])
    await b.sas_same(gid, ida, vb["run"])
    info = await a.group(gid)
    assert [m["verified"] for m in info["members"] if not m["self"]] == [True]
