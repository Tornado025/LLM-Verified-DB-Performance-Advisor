| data | model | run | shapes | calls | saturated | safety rej. | unplannable | index after filter | stats | rewrites tested | wall-clock rewrites | completion tokens | median s/call |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| instacart | ollama/llama3.1:8b | rep1 | 8/8 | 68 | 4 | 66 | 6 | 19 | 17 | 2/42 | 0 | 25,894 | 8.3 |
| instacart | ollama/qwen2.5-coder:7b | rep1 | 8/8 | 71 | 3 | 50 | 3 | 21 | 9 | 2/27 | 20 | 23,617 | 7.3 |
| instacart | opencode/claude-haiku-5-5 | rep1 | 8/8 | 44 | 8 | 3 | 0 | 12 | 10 | 3/5 | 0 | 58,184 | 5.8 |
| instacart | opencode/deepseek-v4-pro | rep1 | 8/8 | 50 | 6 | 4 | 0 | 15 | 6 | 1/4 | 0 | 621,888 | 168.1 |
| instacart | opencode/gemini-4-argon | rep1 | 8/8 | 42 | 8 | 0 | 0 | 20 | 3 | 2/3 | 0 | 9,633 | 6.9 |
| instacart | opencode/gpt-6-luna | rep1 | 8/8 | 36 | 8 | 2 | 0 | 10 | 0 | 2/2 | 0 | 25,821 | 4.2 |
| instacart | opencode/kimi-k3.1-pro | rep1 | 8/8 | 43 | 8 | 0 | 0 | 11 | 3 | 4/5 | 0 | 217,478 | 44.6 |
| instacart | opencode/qwen4-max | rep1 | 8/8 | 68 | 4 | 8 | 0 | 17 | 31 | 3/6 | 0 | 105,304 | 21.3 |
| synthetic | ollama/llama3.1:8b | rep1 | 8/8 | 74 | 2 | 70 | 7 | 20 | 15 | 3/43 | 0 | 27,467 | 8.0 |
| synthetic | ollama/qwen2.5-coder:7b | rep1 | 8/8 | 74 | 3 | 47 | 6 | 21 | 9 | 2/35 | 20 | 24,397 | 7.3 |
| synthetic | opencode/claude-haiku-5-5 | rep1 | 8/8 | 46 | 8 | 1 | 0 | 13 | 11 | 4/6 | 0 | 60,847 | 6.3 |
| synthetic | opencode/deepseek-v4-pro | rep1 | 8/8 | 43 | 7 | 4 | 0 | 13 | 5 | 2/5 | 0 | 448,535 | 148.3 |
| synthetic | opencode/gemini-4-argon | rep1 | 8/8 | 39 | 8 | 1 | 0 | 18 | 5 | 2/2 | 0 | 8,193 | 6.8 |
| synthetic | opencode/glm-5.4 | rep1 | 6/8 (cut) | 33 | 5 | 2 | 0 | - | - | - | - | 172,128 | 54.3 |
| synthetic | opencode/gpt-6-luna | rep1 | 8/8 | 41 | 7 | 4 | 0 | 9 | 0 | 2/5 | 0 | 35,617 | 4.7 |
| synthetic | opencode/kimi-k3.1-pro | rep1 | 5/8 (cut) | 37 | 5 | 0 | 0 | - | - | - | - | 167,954 | 42.1 |
| synthetic | opencode/qwen4-max | rep1 | 8/8 | 70 | 5 | 9 | 0 | 12 | 34 | 3/4 | 0 | 117,647 | 21.6 |
