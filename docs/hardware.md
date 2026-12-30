# Hardware

What the local server needs to run Gemma 4 E2B, the default model. With Ollama, LM Studio
or a server elsewhere, their requirements count instead, and `proofread` itself needs next
to nothing.

**Sizes on this page are exact or calculated. Speeds are estimates: they were worked out
from the size of the model and have not been measured, except those for
[Gemma 4 E4B](#gemma-4-e4b).** Run
[`proofread --bench`](#measure-it-yourself) to see what your computer does.

## Short version

| | Works | Comfortable |
| --- | --- | --- |
| Memory | 8 GB RAM | 16 GB RAM, or a graphics card with 4 GB of its own |
| Processor | any 64-bit x86 or ARM | with AVX2: Intel since 2013 (Haswell), AMD since 2015 (Excavator, all Ryzen) |
| Graphics | none needed | anything with a Vulkan driver |
| Free disk space | 4 GB | |

Some Pentium, Celeron and Atom processors lack AVX2, even newer ones.
`grep -c avx2 /proc/cpuinfo` prints 0 there.

## Memory

About **3 GB**, all the time while the server runs:

| Part | Size |
| --- | --- |
| Model | 2.62 GB, the size of the file |
| Cache for 4096 tokens of context | about 0.08 GB |
| Working memory of llama.cpp | a few hundred MB, estimated |

- **On the CPU** this is normal RAM. The model is mapped from the file, so Linux can drop
  parts of it when memory gets tight, and corrections become slow then.
- **On integrated graphics** it is normal RAM too, but Linux can't drop it.
- **On a graphics card** it is the card's own memory. Games and other models share that.

`proofread-llm-off` frees all of it and `proofread-llm-on` loads the model again. A larger
`contextSize` costs about 18 MB for each 1000 tokens, plus some working memory.

## Disk

| Part | Download |
| --- | --- |
| Model | 2.62 GB |
| llama.cpp for the CPU | 23 MB |
| llama.cpp for Vulkan | 37 MB |
| llama.cpp for CUDA, with NVIDIA's libraries | 0.8 GB |

`scripts/install-linux.sh` stops if less than 3.6 GB are free. GTK 4 and Python come on top,
if they aren't installed already. Ollama has its own copy of the model: `gemma4:e2b` is
larger, at least 4.6 GB.

## Which backend

| Backend | For | Notes |
| --- | --- | --- |
| `cpu` | every computer | Leaves the graphics alone. All cores are busy for the few seconds of a correction. |
| `vulkan` | AMD, Intel and NVIDIA graphics, also integrated | The best choice if you have a GPU. Falls back to the CPU by itself. |
| `cuda` | NVIDIA cards, only x86-64 | 0.8 GB larger, and only worth it if Vulkan makes trouble. Built with CUDA 12.8, so use a driver of the 570 series or newer. Doesn't fall back to the CPU. |

Vulkan needs a driver for your graphics. Fedora, Debian and Ubuntu bring it with Mesa, and
the installer adds it there. On Arch, the installer offers `vulkan-radeon` or `vulkan-intel`
to match your GPU; for NVIDIA it only prints a hint, because `nvidia-utils` replaces the
nouveau driver, so install that one yourself if you want it. If the popup says "CPU statt GPU", or
`proofread-llm-status` says that Vulkan doesn't work, this is the first thing to check.

**Integrated graphics are not much faster than the processor** when the model writes,
because both read it from the same RAM. They leave the processor free, though, and read long
texts faster.

## Speed

The model writes the whole text again, with the corrections in it. So the time depends on
the length of the text, and on how fast the memory is: for each word piece (token) the
computer reads about 1.3 GB of the model.

| Memory | Example | Tokens per second | A sentence (30 tokens) | A paragraph (150 tokens) |
| --- | --- | --- | --- | --- |
| DDR4, two modules | older laptop or PC | 15–25 | 1–2 s | 6–10 s |
| DDR5 or LPDDR5 | current laptop or PC | 25–45 | about 1 s | 3–6 s |
| Graphics card with its own memory | 6 GB or more | 80 and more | below 1 s | below 2 s |

These are estimates, see above. With a single memory module, expect half. The real time can
be shorter, because the server guesses ahead from your text (speculative decoding).

The first correction after a start isn't slower: the server reads its fixed instruction as
soon as it is up. The popup opens right away in any case and shows the progress.

## Gemma 4 E4B

On NixOS, `services.proofread-llm.model = "e4b"` runs the larger Gemma 4 E4B, see
[nixos.md](nixos.md#gemma-4-e4b-on-an-nvidia-card). Measured on one PC with an RTX 2080 Ti
(11 GB) and an NVMe SSD, with `backend = "cuda"` and the default settings:

| | E2B | E4B |
| --- | --- | --- |
| Download | 2.62 GB | 4.22 GB |
| Graphics memory | 3.2 GB | 5.5 GB |
| Start, file not in RAM yet | 2.2 s | 3.2 s |
| Start, file still in RAM | 1.2 s | 1.6 s |
| Tokens per second | about 185 | about 117 |
| A sentence of 28 words | 0.2 s | 0.3 s |

So take a card with 8 GB for E4B. With 6 GB it gets tight next to a desktop; `parallel = 1`
saves about 0.7 GB (calculated). From a slower disk, the first start takes longer.

## Measure it yourself

```sh
proofread --bench
```

It corrects a few built-in texts three times and shows how long the first word and the whole
answer took, and how many words came out right. If it is too slow:

1. `proofread-llm-status`: does it run on the backend you expect?
2. Check shorter texts, for example one paragraph at a time.
3. Point `proofread` to a faster computer, see [config.md](config.md#vllm-or-a-remote-server).
   Your texts then leave this one.
