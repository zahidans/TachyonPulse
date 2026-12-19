from dataclasses import dataclass,asdict
@dataclass
class SampleRecords:
    pid:int
    thread_id:int
    timestamp:float
    function:str
    filename:str
    line_number:int
    cpu_usage:float
    memory_usage:int

sample=SampleRecords(
       pid=1234,
       thread_id=45652,
       timestamp=569.9,
       function="get data",
       filename="collector.py",
       line_number=20,
       cpu_usage=20.5,
       memory_usage=1036589,
)
data=asdict(sample)
print(data)