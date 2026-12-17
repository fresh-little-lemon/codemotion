"""Re-render captured first messages inside the deployed gateway image. No inference."""

import json
import sys
from deepseek_recipe import ConversionOptions, DeepseekV41Encoding, MessagesRequest, ModelVersion

options = ConversionOptions().with_model_alias("deepseek-v4.1-flash", ModelVersion.DeepseekV41Flash)
results = []
for body in json.load(sys.stdin):
    request = MessagesRequest(json.dumps(body).encode()).convert(options)
    text = str(DeepseekV41Encoding().render_conversation(request.conversation).prompt)
    results.append(
        dict(
            ultra="Ultracode is on: optimize" in text,
            reference="# Workflow authoring reference" in text,
            goal="A session-scoped Stop hook is now active" in text,
            characters=len(text),
        )
    )
print(json.dumps(results))
