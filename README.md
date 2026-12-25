# AzureStudio

A small web studio that turns a text prompt into a short video clip using models
in your own Azure subscription.

Two generation modes, picked per clip:

| Mode | What it does | Azure model | Cost |
|---|---|---|---|
| **Animated image** | Generates one image, then adds camera motion (zoom / pan) locally with ffmpeg | `FLUX.2-pro` (tested), other FLUX models, or a `gpt-image` model | Low: one image per clip, about 4 US cents with FLUX.2-pro |
| **Sora video** | True text-to-video | `sora-2` or `sora` (see note below) | High: billed per second of video |

A third **Demo** mode makes placeholder clips with no Azure calls, so you can try
the app before anything is set up.

## 1. Run it

Needs Python 3.10+.

```bash
python -m venv .venv
```

```bash
source .venv/bin/activate
```

```bash
pip install -r requirements.txt
```

```bash
uvicorn app.main:app --port 8000
```

Open http://127.0.0.1:8000. Without a `.env` file it starts in demo mode.

## 2. Connect your Azure subscription

Install the [Azure CLI](https://aka.ms/azure-cli), then:

```bash
az login
```

```bash
./infra/setup.sh
```

The script creates a resource group (`azurestudio-rg`) with one Azure AI Foundry
resource, tries to deploy an image model and a video model, and writes the
endpoint, key and deployment names to `.env`. Restart the studio afterwards.
Modes whose model could not be deployed stay greyed out in the UI.

On Windows, run the script from WSL, Git Bash, or Azure Cloud Shell (then copy
the generated `.env` next to this README).

To set it up by hand instead, copy `.env.example` to `.env` and fill it in.

### What a free trial can deploy (checked December 2026, East US 2)

- `FLUX.2-pro` deploys and works; the setup script picks it first.
- The `gpt-image` models have a quota of 0 on a free trial.
- No video model was deployable: `sora-2` is retired on Azure and nothing has
  replaced it in the regions checked. The Sora mode stays in the code, untested
  against a live endpoint, for when a video model is available to you.

### If a model will not deploy

Free-trial subscriptions are restricted, and this is the most likely place to
get stuck:

- **Quota is 0 / "InsufficientQuota".** Trial subscriptions often get no quota
  for image and video models. Upgrading to pay-as-you-go keeps your remaining
  trial credit and usually unlocks quota (Portal > Subscriptions > Upgrade).
- **Model not offered in the region.** Try another region:
  `LOCATION=swedencentral RESOURCE_NAME=azurestudio-se ./infra/setup.sh`
- **Access not approved.** Some models (the `gpt-image` family, Sora) require a one-time
  access request; the deployment error message links to the form.

### Watching your credit

- `DAILY_CLIP_LIMIT` in `.env` (default 20) caps how many clips are sent to
  Azure per day. Demo clips do not count.
- Start with 4-second clips; Sora is billed per second.
- Check spend in the Azure Portal under Cost Management.
- Delete everything when finished: `az group delete --name azurestudio-rg`

## Put it online (optional)

```bash
./infra/deploy-vm.sh
```

This creates a small VM (`Standard_B2ats_v2` in North Central US by default),
installs the studio behind Caddy with an automatic HTTPS certificate, and sets a
sign-in password. If `.env` has no `STUDIO_PASSWORD`, a random one is generated
and saved there. Re-run the script to push new code or a changed `.env`.

To push new code only, from any machine signed in to Azure (for example the
Portal's Cloud Shell), with no `.env` needed:

```bash
./infra/deploy-vm.sh --update
```

It keeps the address, password and Azure settings already on the VM. The deploy
also installs Blender on the VM for the Sequences page; the first time this
adds 10-15 minutes.

- To use your own domain, point its DNS A record at the VM's public IP, set
  `STUDIO_DOMAIN` in `.env`, and re-run the script. Both addresses then work.
- Only ports 80 and 443 are open; there is no SSH port. The script installs
  through Azure's run-command channel.
- `Standard_B1s` is the usual free-tier size, but free-trial subscriptions are
  often blocked from it in the main regions. Override with `VM_SIZE` and
  `VM_LOCATION` if yours allows it.
- Check the free-services page in the Azure Portal to confirm which VM hours,
  disk and public IP your account covers; anything else draws on your credit.
- Stop paying for it: `az vm deallocate -g azurestudio-rg -n azurestudio-vm`

### Automatic deploys with GitHub Actions

`.github/workflows/deploy.yml` runs the tests whenever the studio's code
changes, and on the deploy branch runs `./infra/deploy-vm.sh --update` only if
they pass. The deploy fails if the studio does not come back up; if the VM is
stopped it is skipped with a warning (start the VM, then re-run the job). Pull
requests run the tests only. It signs in to Azure with OpenID Connect, so no Azure password or
key is stored in GitHub. Connect it once, from a terminal signed in to the
studio's Azure directory:

```bash
./infra/setup-github-deploy.sh
```

This creates an app registration that trusts only workflow runs on the deploy
branch and can manage only the VMs in `azurestudio-rg`. If the GitHub CLI is
signed in, it saves the three IDs as repository secrets; otherwise it prints
them for you to add under Settings > Secrets and variables > Actions. Until the
secrets exist, the workflow skips the deploy with a notice.

Whenever `STUDIO_PASSWORD` is set, every API and video URL requires sign-in.
Leave it empty for local use.

## Sequences: previs with Blender

The **Sequences** tab stages a multi-shot sequence in 3D before any image is
paid for, then uses that staging to guide the final frames:

1. **Check framing** renders one Blender frame per shot (seconds, free).
2. **Render animatic** renders every frame with Cycles and cuts the shots
   together with slates (minutes, free).
3. **Finish with FLUX** generates one guided key frame per shot (one Azure image
   each, counted against `DAILY_CLIP_LIMIT`), animates it and cuts the final video.

The shot list is edited as JSON: a set built from simple shapes (sea, ground,
cliff, box, tower, cylinder, house, tree, rock, figure), a sun and sky, and one
camera move per shot.

### Draft shot list: from an idea to a shot list

Type an idea ("a fox crossing a frozen lake at dawn") and **Draft shot list**
fills in the editor. A chat model writes the draft in film terms: set pieces
roughly placed (or standing *on* a cliff or box), and shots described by
subject, shot size, angle, the compass side the camera stands on, and a camera
move. `app/draft.py` then works out every position, lens and camera path, keeps
cameras out of solid pieces, and the result is checked before you see it.
Nothing is saved or rendered until you press a step, so check it with
**Check framing** first.

Drafting needs a chat model on the same Azure resource. Deploy one with:

    ./infra/add-chat-model.sh

It tries `gpt-5.4-mini`, then `gpt-5-mini`, `gpt-4.1-mini` and `gpt-4o-mini`,
writes `AZURE_CHAT_DEPLOYMENT` to `.env`, and, if the VM is running, switches
the feature on there too. A draft costs a fraction of a cent; the studio allows
100 a day. Without a chat model the idea box is hidden. The
server fixes the previs at 480x270, 8 fps, at most 8 shots of 6 seconds.

The server needs Blender's Python module. `infra/deploy-vm.sh` installs it on
the VM. Locally, create a Python 3.13 environment with `pip install bpy` and
point `BLENDER_PYTHON` in `.env` at its `python`; without it the tab still opens
but steps 1 and 2 are disabled. Step 3 needs `AZURE_IMAGE_DEPLOYMENT=FLUX.2-pro`.

The same steps work from the command line:

```bash
python previs/stage.py previs/lighthouse.json out/previs
```

```bash
python previs/animatic.py previs/lighthouse.json out/previs out/animatic.mp4
```

```bash
python -m previs.finish previs/lighthouse.json out/previs out/final
```

1. **Staging** (`stage.py`): builds the set from simple shapes described in a
   JSON shot list (sea, cliff, tower, house, rock, figure), places a sun and
   sky, and animates one camera per shot (position, look-at target, lens).
2. **Previs**: renders every frame with Cycles on the CPU, about 3 seconds per
   640x360 frame on 4 cores. `--still` renders one frame per shot for a quick
   framing check.
3. **Animatic** (`animatic.py`): cuts the shots together with a slate bar
   showing shot name, lens, frame count and running time.
4. **Finish** (`finish.py`): sends each shot's previs key frame to FLUX.2-pro as
   a reference image, with a layout description computed from the 3D scene
   (where each object sits in frame, where the horizon is), then animates the
   result and cuts the shots in the animatic's order and timing. One image is
   billed per shot.

What testing showed: FLUX.2-pro given only the previs image keeps the subject
but reframes the shot; adding the computed layout text makes it follow the
staging closely, though not pixel for pixel. FLUX.1-Kontext-pro keeps shapes
pixel-exact but leaves them looking like the blockout.

## How it works

```
app/
  main.py            FastAPI routes: /api/config, /api/clips, /media/<id>.mp4
  studio.py          clip store (data/clips.json) and background rendering
  sequences.py       sequence store, shot-list validation, Blender and FLUX jobs
  providers/
    image.py         Azure image generation -> animate.py
    sora.py          Azure Sora: submit job, poll, download
    demo.py          local placeholder
    animate.py       ffmpeg pan/zoom
  static/            the browser UI (plain HTML/CSS/JS)
previs/              Blender staging, animatic and FLUX finishing scripts
infra/setup.sh       creates the Azure AI resource and model deployment
infra/deploy-vm.sh   hosts the studio on a VM with HTTPS and a password
```

Finished clips are saved in `data/videos/`. The API key stays on the server and
is never sent to the browser. Without `STUDIO_PASSWORD` the server has no
login, so keep it bound to `127.0.0.1` (the default).

`sora.py` supports both Azure Sora API shapes and picks by deployment name:
`/openai/v1/videos` for Sora 2, and the preview
`/openai/v1/video/generations/jobs` for the original Sora. Set
`AZURE_SORA_API_STYLE` to `videos` or `jobs` to force one.

## Tests

```bash
pip install -r requirements-dev.txt
```

```bash
pytest
```

The tests run the full pipeline in demo mode and exercise the Azure providers
against a fake Azure endpoint; they make no real Azure calls.
