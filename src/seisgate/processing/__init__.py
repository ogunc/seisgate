"""Processing core: pure functions on TimeSeries or Record (docs/processing.md).

Each operation returns a new object and never mutates its input. Called on a Record, it
processes every component and appends one ProcessingStep (source seisgate) to the record's
provenance; called on a TimeSeries, it only transforms the samples. numpy and scipy only.
"""
