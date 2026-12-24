def aggregate_records(records):
    aggregated={}
    for record in records:
        function_name=record["function"]

        if function_name in aggregated:
            aggregated[function_name]["count"]+=1
            aggregated[function_name]["total_time"]+=record["time"]
        else:
            aggregated[function_name] ={
                 "count":1,
                 "total_time":record["time"]
            }
    return aggregated
if __name__=="__main__":
        records=[
            {"function":"main","time":2},
            {"function":"login","time":4},
            {"function":"main","time":3},
            {"function":"main","time":5},
            {"function":"main","time":2},
            {"function":"main","time":1},
            {"function":"main","time":2},
            {"function":"main","time":3},
            {"function":"main","time":4}
        ]
        result=aggregate_records(records)
        print(result)
               
                                        
        
    