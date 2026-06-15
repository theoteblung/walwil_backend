# Wala Wili — Claude Code Skills

Seven focused skills that give Claude Code persistent context about the
`wala_wili_backend` project, so you don't re-explain the architecture each session.

## Skills
| Skill | Use it when you're working on… |
|---|---|
| `wala-wili-architecture` | anything in the repo — read first to orient (file map, data flow, design rules) |
| `wala-wili-itinerary-engine` | scoring, clustering, scheduling, transport, planning modes (itinerary_service.py) |
| `wala-wili-llm-providers` | the LLM layer, prompts, local model, providers (llm_service.py) |
| `wala-wili-google-maps` | geocode / places / routes / ToS (google_maps_service.py) |
| `wala-wili-rest-api` | endpoints + request/response contract (controllers, schemas.py) |
| `wala-wili-frontend-tester` | the browser test page (index.html) |
| `wala-wili-run-ops` | running, config, Docker, model switching, demos |

## Install (project-level — recommended)
From your project root, copy each skill folder into `.claude/skills/`:

```bash
mkdir -p .claude/skills
cp -R wala-wili-* .claude/skills/
```

Commit `.claude/skills/` with the repo so your whole team gets them.

## Install (personal — all your projects)
```bash
mkdir -p ~/.claude/skills
cp -R wala-wili-* ~/.claude/skills/
```

## Verify
In Claude Code, run `/skills` (or ask "what skills are available?"). Each skill
loads automatically when its description matches the task — you don't invoke them
by hand. Start a task like "add a dinner slot to each day" and the itinerary-engine
skill should kick in.

## Keeping them current
These describe the project as of this bundle. When the code changes
substantially (new endpoint, new planning mode, renamed function), update the
matching SKILL.md so the guidance stays accurate.
