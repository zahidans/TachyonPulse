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
def test_aggregate_multiple_snapshots():
    snapshots=[
        {
            "records":[
                {"function":"main"},
                {"function":"login"}
            ]
        },
        {
            "records":[
                {"function":"main"},
                {"function":"home"}
            ]
        }
    ]
    result=aggregate_records(snapshots)

    assert result["main"]["count"]==2
    assert result["login"]["count"]==1
    assert result["home"]["count"]==1

def test_aggregator_empty_snapshots():
    snapshots=[]
    result=aggregate_records(snapshots)

    assert result=={}

def test_aggregator_empty_records():
    snapshots=[
        {"records":[]}
    ]
    result=aggregate_records(snapshots)
    assert result =={}