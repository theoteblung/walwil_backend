#!/usr/bin/env bash
# =====================================================================
#  run_local_model.sh  —  start a local MLX model for Wala Wili testing
# ---------------------------------------------------------------------
#  Apple Silicon only.  One-time:  pip install mlx-lm
#
#  Usage:
#    ./run_local_model.sh                 # default: qwen4
#    ./run_local_model.sh qwen14          # by shortcut (see MODELS.md)
#    ./run_local_model.sh mlx-community/Some-Other-Model-4bit
#    ./run_local_model.sh qwen14 8081     # custom port
# =====================================================================
set -e

PORT="${2:-8080}"

case "$1" in
  llama3)    MODEL="mlx-community/Llama-3.2-3B-Instruct-4bit" ;;
  qwen4|"")  MODEL="mlx-community/Qwen3-4B-Instruct-2507-4bit" ;;
  phi4)      MODEL="mlx-community/Phi-4-mini-4bit" ;;
  qwen8)     MODEL="mlx-community/Qwen3-8B-4bit" ;;
  llama8)    MODEL="mlx-community/Meta-Llama-3.1-8B-Instruct-4bit" ;;
  qwen14)    MODEL="mlx-community/Qwen3-14B-4bit" ;;
  *)         MODEL="$1" ;;   # anything else = treat as a full HF repo path
esac

echo "------------------------------------------------------------"
echo " Starting MLX model server"
echo "   model : $MODEL"
echo "   port  : $PORT"
echo ""
echo " Put these in config.ini so the backend uses the same model:"
echo "   [llm]"
echo "   provider = local"
echo "   local_model = $MODEL"
echo "   local_base_url = http://localhost:$PORT/v1"
echo "------------------------------------------------------------"

# Requires mlx-lm:  pip install mlx-lm
exec mlx_lm.server --model "$MODEL" --port "$PORT"
