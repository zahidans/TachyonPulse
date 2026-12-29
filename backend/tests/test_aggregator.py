from backend.processor.aggregator import aggregate_records
def test_aggregate_records():
    snapshots=[
        {
            "records":[
                    {"function":"main"},
                    {"function":"login"},
                    {"function":"main"}
            ]  
        }
    ]
    result=aggregate_records(snapshots)

    assert result["main"]["count"]==2
    assert result["login"]["count"]==1