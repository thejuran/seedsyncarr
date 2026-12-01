# Deferred items: Phase 131.1

## Found during 131.1-15

- **`ModelBuilder.set_extracted_files` never invalidates the cache after the first call** (`src/python/controller/model_builder.py:113`). The controller passes the same `persist.extracted_file_names` set object every time. The builder stores the reference and compares the new value with the old one, which is that same object, so the comparison is always equal and the cached model is not rebuilt. A release added to the extracted list therefore stays DOWNLOADED in the model until some other input changes. This predates the phase and is unrelated to staging. It was seen in a controller-level test, where a published release stayed DOWNLOADED after its extraction result was applied. Pruning was not affected. Suggested fix: compare against a copy, or always invalidate when called from the extraction path.
