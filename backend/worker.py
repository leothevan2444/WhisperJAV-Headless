"""Run only inside the engine virtual environment."""

import json
import os
import sys
from pathlib import Path

if __name__ == "__main__":
    source = Path(sys.argv[2])
    target = Path(sys.argv[3])
    if sys.argv[1] == "translate":
        from translation_policy import provider_policy
        from whisperjav.translate.service import translate_with_config

        params = json.load(sys.stdin)
        with provider_policy(params):
            result = translate_with_config(
                input_path=source, output_path=str(target), **params
            )
        if not result or not Path(result).is_file():
            sys.exit(1)
        if Path(result) != target:
            os.replace(result, target)
    else:
        from whisperjav.modules.srt_postprocessing import convert_srt_to_vtt

        result = convert_srt_to_vtt(source)
        if not result:
            sys.exit(1)
        if Path(result) != target:
            os.replace(result, target)
