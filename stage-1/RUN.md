# Exposure — stage 1: how to run

The service is `app.py` (Python 3.12 standard library only) with the planner in `planner.py`.
It needs no packages, no setup and no network at run time.

## With Docker

From this folder (`stage-1/`):

```sh
docker build -t exposure-stage1 . && docker run --rm -e PORT=8080 -p 8080:8080 -v exposure-data:/data exposure-stage1
```

- `PORT` (default `8080`) is the port the service listens on inside the container.
- State is kept in `DATA_DIR` (default `/data` in the image). The service writes an append-only
  journal and syncs it to disk before it sends each response, so state survives a restart or a
  kill of the container. The image declares `/data` as a volume. The named volume
  (`-v exposure-data:/data`) keeps state across `docker rm` too, and you can leave it out.
- `GET /health` answers `200` once the service is ready.

## Without Docker

```sh
cd stage-1
PORT=8080 python app.py
```

`DATA_DIR` defaults to `./data` next to `app.py`. On Windows PowerShell, use
`$env:PORT=8080; python app.py`.

## Planner policy

`PLAN_POLICY=reference` selects exactly the starting policy of spec §14. The default
(`greedy`) does better. For each deployment and package in a window, it upgrades to the newer
released version that removes the most weight, counting any exposures that version would open,
and ranks those upgrades by the weight they remove. It still fills every slot rule 4 requires.
`tools/compare_policies.py` compares the policies offline on the world_1 quarters.
