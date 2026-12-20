| Variante | Exactitud test [IC 95 %] | Recall fuera de alcance | Macro-F1 | Δ vs base (McNemar p) | Escala a Haiku | s/mensaje | Tokens prompt | Memoria GB | Legado (120) |
|---|---|---|---|---|---|---|---|---|---|
| LoRA (semilla 1) (`lora_s1`) | 96.1% [94.6%–97.5%] | 90.5% | 0.962 | +5.9% (p=0.000) | — | 0.56 | 860 | 5.8 | 90.0% |
| Cascada emb_lora_haiku@5% (`cascada:emb_lora_haiku@5%`) | 96.0% [94.4%–97.4%] | 93.7% | 0.958 | +5.7% (p=0.000) | 4.8% | 0.27 | — | — | 88.3% |
| Cascada lora_haiku@5% (`cascada:lora_haiku@5%`) | 96.0% [94.4%–97.5%] | 95.2% | 0.958 | +5.7% (p=0.000) | 5.7% | 0.34 | — | — | 88.3% |
| LoRA (semilla 2) (`lora_s2`) | 95.3% [93.6%–96.9%] | 90.5% | 0.954 | +5.1% (p=0.000) | — | 0.56 | 860 | 5.8 | 89.2% |
| Cascada emb_lora_haiku@0% (`cascada:emb_lora_haiku@0%`) | 95.0% [93.3%–96.7%] | 92.1% | 0.949 | +4.8% (p=0.000) | 0.0% | 0.06 | — | — | 90.0% |
| Cascada ollama_base_haiku@100% (`cascada:ollama_base_haiku@100%`) | 94.9% [93.2%–96.6%] | 92.1% | 0.948 | +4.7% (p=0.000) | 18.6% | 1.14 | — | — | 90.8% |
| LoRA + caché KV del system prompt (`lora_cache`) | 94.7% [93.0%–96.4%] | 93.7% | 0.946 | +4.5% (p=0.000) | — | 0.08 | 860 | 5.4 | 90.0% |
| LoRA + kNN en el prompt (`lora_knn`) | 94.7% [93.0%–96.3%] | 85.7% | 0.950 | +4.5% (p=0.000) | — | 0.91 | 1371 | 6.1 | 85.8% |
| LoRA (semilla 0) (`lora_s0`) | 94.7% [93.0%–96.4%] | 93.7% | 0.946 | +4.5% (p=0.000) | — | 0.57 | 860 | 5.8 | 90.0% |
| Cascada lora_haiku@0% (`cascada:lora_haiku@0%`) | 94.7% [93.0%–96.4%] | 93.7% | 0.946 | +4.5% (p=0.000) | 0.0% | 0.08 | — | — | 90.0% |
| Cascada emb_mejor@5% (`cascada:emb_mejor@5%`) | 94.6% [92.9%–96.3%] | 85.7% | 0.946 | +4.3% (p=0.000) | 3.9% | 0.91 | — | — | 88.3% |
| Cascada ollama_base_haiku@20% (`cascada:ollama_base_haiku@20%`) | 94.3% [92.4%–96.0%] | 87.3% | 0.942 | +4.0% (p=0.001) | 13.6% | 0.91 | — | — | 90.0% |
| Cascada ollama_mejor_haiku@5% (`cascada:ollama_mejor_haiku@5%`) | 94.1% [92.2%–95.8%] | 87.3% | 0.942 | +3.9% (p=0.004) | 5.6% | 0.72 | — | — | 88.3% |
| Cascada emb_mejor@0% (`cascada:emb_mejor@0%`) | 94.0% [92.1%–95.7%] | 84.1% | 0.941 | +3.7% (p=0.003) | 0.0% | 0.72 | — | — | 85.0% |
| Mejor prompt elegido en dev (`mejor_prompt`) | 93.3% [91.3%–95.2%] | 84.1% | 0.934 | +3.1% (p=0.013) | — | 0.99 | 1871 | 6.2 | 84.2% |
| Haiku 5.5 por API, definiciones contrastivas (`haiku_contrastiva`) | 93.2% [91.2%–95.0%] | 95.2% | 0.930 | +2.9% (p=0.045) | — | 4.40 | 3074 | — | 90.8% |
| LoRA con prompt corto (sin definiciones, 1 época) (`lora_corto`) | 92.9% [90.8%–94.9%] | 87.3% | 0.928 | +2.6% (p=0.043) | — | 0.17 | 222 | 5.3 | 84.2% |
| Nemotron por Ollama (producción), mejor prompt (`ollama_mejor`) | 92.1% [89.9%–94.1%] | 84.1% | 0.922 | +1.9% (p=0.182) | — | 0.44 | 1863 | 17.1 | 86.7% |
| Cascada ollama_mejor_haiku@0% (`cascada:ollama_mejor_haiku@0%`) | 92.1% [89.9%–94.1%] | 84.1% | 0.922 | +1.9% (p=0.182) | 0.0% | 0.44 | — | — | 86.7% |
| Cascada ollama_base_haiku@10% (`cascada:ollama_base_haiku@10%`) | 91.6% [89.5%–93.8%] | 74.6% | 0.916 | +1.4% (p=0.281) | 8.5% | 0.65 | — | — | 90.0% |
| Cascada ollama_base_haiku@5% (`cascada:ollama_base_haiku@5%`) | 90.7% [88.4%–92.9%] | 68.2% | 0.906 | +0.5% (p=0.788) | 4.2% | 0.45 | — | — | 90.8% |
| Nemotron, prompt original (base) (`base`) | 90.2% [87.9%–92.6%] | 74.6% | 0.899 | — | — | 0.43 | 860 | 5.4 | 86.7% |
| Nemotron por Ollama (producción), prompt original (`ollama_base`) | 90.1% [87.8%–92.4%] | 61.9% | 0.901 | -0.2% (p=1.000) | — | 0.25 | 852 | 19.5 | 88.3% |
| Cascada ollama_base_haiku@0% (`cascada:ollama_base_haiku@0%`) | 90.1% [87.8%–92.4%] | 61.9% | 0.901 | -0.2% (p=1.000) | 0.0% | 0.25 | — | — | 88.3% |
| Embeddings + regresión logística (sin LLM) (`emb_logistica`) | 85.6% [83.0%–88.2%] | 60.3% | 0.859 | -4.7% (p=0.004) | — | 0.02 | — | — | 77.5% |
| Embeddings + kNN (sin LLM) (`emb_knn`) | 78.3% [75.0%–81.4%] | 12.7% | 0.786 | -11.9% (p=0.000) | — | 0.02 | — | — | 73.3% |
| Embeddings + centroide (sin LLM) (`emb_centroide`) | 77.0% [73.8%–80.2%] | 22.2% | 0.781 | -13.2% (p=0.000) | — | 0.02 | — | — | 74.2% |
