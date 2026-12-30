#!/usr/bin/env python3
"""Isolated gesture mapping/mode-voting regression harness.

Reads pinned line ranges from the product's C++ sources, compiles them with
in-memory PWM/LED/sleep/ROS stubs in an artifact temp directory, and runs the
resulting test binary. It never starts the production node or touches hardware.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SOURCE_ROOT = (
    REPO_ROOT / "app" / "ros_ws" / "src" / "magicbox_gesture_interaction"
)
DEFAULT_ARTIFACTS = "/userdata/magicbox-tests/gesture"


def artifacts_dir() -> Path:
    """Return the artifact directory, refusing paths inside the repository."""
    path = Path(
        os.environ.get("MAGICBOX_TEST_ARTIFACTS", DEFAULT_ARTIFACTS)
    ).expanduser().resolve()
    if path == REPO_ROOT or REPO_ROOT in path.parents:
        raise RuntimeError(
            f"MAGICBOX_TEST_ARTIFACTS must be outside the repository: {path}"
        )
    path.mkdir(parents=True, exist_ok=True)
    return path


def load(name: str, expected_hash: str):
    data = (SOURCE_ROOT / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_hash:
        raise ValueError("Re-review changed source before executing: " + name)
    return lambda i, j: "\n".join(data.decode().splitlines()[i - 1:j]) + "\n"


def build_cpp() -> str:
    gh = load(
        "include/gesture_interaction/gesture_control_node.h",
        "d5f9c8e5134175b53d934e5a0f51438133665af34328d3b01ff469f8ce69e03a",
    )
    ah = load(
        "include/gesture_interaction/actuators_control.h",
        "01ef549767bf568438ccbf12cdc4b8a9f7508e9ea9f3800edfd02957bda11aa7",
    )
    g = load(
        "src/gesture_control_node.cpp",
        "f28f55d1f1a08f90ea1f28176e652b85f6149f3e0d012376454c1cde047bd27a",
    )
    a = load(
        "src/actuators_control.cpp",
        "d929014b166ed3cba5ff015731c7b2034eaa3f1c7c074dd0b242e95dfbd2bc43",
    )
    return r'''
#include <bits/stdc++.h>
using namespace std;
#define RCLCPP_INFO(...)
#define RCLCPP_WARN(...)
namespace ai_msgs::msg {
struct Attribute {double value; string type="gesture";};
struct Target {vector<Attribute> attributes; string type="hand";};
struct PerceptionTargets {using ConstSharedPtr=const PerceptionTargets*; vector<Target> targets;};
}
using namespace ai_msgs::msg;
using Trace=vector<pair<int,float>>;
Trace duty,initial,pins;
vector<int> delays;
void fake_sleep(chrono::milliseconds d){ delays.push_back(d.count()); }
struct HobotPWM {
 void addPWM(int p,int hz){pins.emplace_back(p,hz);}
 void startPWM(int i,float v){initial.emplace_back(i,v);}
 void setDutyCycle(int i,float v){duty.emplace_back(i,v);}
};
vector<string> light;
struct WS2812B {WS2812B(int n){assert(n==4);} void clear(){light.push_back("off");}
void set_all_same_color(int r,int g,int b){light.push_back(to_string(r)+","+to_string(g)+","+to_string(b));}};
void reset(){duty.clear();initial.clear();pins.clear();delays.clear();light.clear();}
''' + ah(10, 79) + a(11, 162).replace(
        "std::this_thread::sleep_for", "fake_sleep"
    ) + gh(20, 30) + '''
namespace rclcpp {
atomic<int> loops{0};
bool ok(){return true;}
struct WallRate { WallRate(int){} void sleep(){loops++;this_thread::sleep_for(chrono::milliseconds(1));} };
}
struct GestureControlNode {
GestureControlNode():robotLegs_ptr_(new ActuatorsControl(33,32)){}
~GestureControlNode();
''' + gh(42, 54) + gh(59, 59) + gh(63, 65) + '''
void init(float left_duty=DEFAULT_LEFT_DUTY,float right_duty=DEFAULT_RIGHT_DUTY){
''' + g(32, 42) + '''}
void tick(){ control_step(); }
int frame(vector<int> vals,bool empty=false,string type="gesture",string who="hand"){
 PerceptionTargets msg;
 if(!empty){Target t;t.type=who;for(int v:vals)t.attributes.push_back({double(v),type});msg.targets.push_back(t);}
 SmartTopicCallback(&msg);return gesture_value_;
}
};
''' + g(58, 178) + r'''
int n=0;
void check(bool pass,string name){cout<<(pass?"PASS ":"FAIL ")<<name<<endl;if(!pass)exit(1);n++;}
int main(){
using Node=GestureControlNode;
Node d;d.init();check(initial==Trace{{0,9},{1,7}}&&pins==Trace{{33,50},{32,50}}&&duty==initial,"defaults exchange=true pins 33/32 centers 9/7");
float L=9.25,R=6.75;Trace center{{0,L},{1,R}};
for(int id:{0,2,3,5,11,12,13,14,-1,99}){
 Node x;reset();x.need_exchange_=false;x.init(L,R);
 assert(initial==center&&pins==Trace({{32,50},{33,50}})&&duty==center);
 reset();int v=x.frame({id});x.tick();string tag=to_string(id)+" -> "+to_string(v)+" ";
 if(id==12||id==13){Trace want=id==12?Trace{{0,L},{1,R+5}}:Trace{{1,R},{0,L-5}};
 check(v==id&&duty==want&&delays==vector<int>{50,50},tag+(id==12?"logical right +5":"logical left -5"));reset();x.tick();check(duty.empty(),tag+"same state suppressed");}
 else if(id==3){check(v==3&&duty==Trace{{0,L},{1,R},{0,L+2},{1,R-2}}&&delays==vector<int>{50},tag+"stand");}
 else if(id==2||id==14){Trace seq{{0,L-3},{1,R+3}};for(int i=0;i<5;i++)seq.insert(seq.end(),{{0,L-6},{1,R+5.5f},{0,L-3},{1,R+3}});vector<int> ms(11,60);ms[0]=300;
 check(v==id&&duty==seq&&delays==ms,tag+"shake x5 900ms");}
 else if(id==11){check(v==11&&duty==center&&light==vector<string>{"off","0,255,0"}&&delays==vector<int>{500,500},tag+"off/green 1000ms");}
 else check(v==0&&duty==center,tag+"relax");
 if(id!=11)assert(light.empty());
 duty.clear();delays.clear();int z=x.frame({},true);x.tick();Trace back;
 if(id==3)for(int i=0;i<8;i++)back.insert(back.end(),{{0,L+2-i*.25f},{1,R-2+i*.25f}});
 back.insert(back.end(),center.begin(),center.end());check(z==0&&duty==back&&delays==vector<int>(id==3?8:0,35),tag+"empty targets -> center");
 if(id==11)check(light.size()==3&&light.back()=="off","LED reset on empty targets after OK");
}
Node x;for(int i=0;i<25;i++)x.frame({12});for(int i=0;i<12;i++)assert(x.frame({13})==12);
check(x.frame({13})==13&&x.gesture_value_queue.size()==25,"25-frame mode flips on 13th opposing frame");
Node y;y.init();for(int i=0;i<25;i++)y.frame({11});for(int i=0;i<100;i++)assert(y.frame({},true)==0);
reset();int stale=y.frame({13});y.tick();check(stale==13&&light.empty()&&y.gesture_value_queue.size()==1,"25 OK, 100 empty, first 13 -> 13");
Node z;for(int i=0;i<25;i++)z.frame({2});check(z.frame({})==0&&z.gesture_value_queue.empty(),"missing gesture clears votes immediately");
Node w;check(w.frame({12,14,99,2})==14,"highest supported numeric ID wins");
Node b;check(b.frame({11},false,"age","person")==0&&b.gesture_value_queue.empty(),"ignore person.age");
check(b.frame({11},false,"gesture","person")==11,"accept fused person.gesture");
b.tick();reset();b.frame({12});b.tick();check(light==vector<string>{"off"},"OK to another gesture clears LED");
Node c;c.init();reset();c.frame({2});c.tick();c.last_frame_-=chrono::milliseconds(501);c.tick();check(duty.size()==24&&c.gesture_value_queue.empty()&&c.gesture_value_==0,"timeout stops shake and centers");
Node q;q.frame({12});check(q.frame({13})==13,"tie -> newest");
for(int i=0;i<25;i++)q.frame({12});auto last=q.last_frame_;q.expire_locked(last+chrono::milliseconds(499));check(q.gesture_value_==12,"fresh at 499ms");q.expire_locked(last+chrono::milliseconds(500));check(q.gesture_value_==0&&q.gesture_value_queue.empty(),"expire at 500ms");
for(int i=0;i<25;i++)q.frame({12});q.last_frame_-=chrono::seconds(1);check(q.frame({3})==3,"resume before next tick discards stale votes");
Node f;PerceptionTargets msg;msg.targets.push_back({{{11.5,"gesture"},{14,"age"}}});f.SmartTopicCallback(&msg);check(f.gesture_value_==0,"ignore fractional and unrelated ID");
reset();{Node t;t.frame({11});t.tick();}check(light.back()=="off"&&duty.back()==make_pair(1,7.f),"destructor clears OK and centers");
reset();{Node t;t.gesture_control_thread_=thread(&Node::gesture_control_loop,&t);while(!rclcpp::loops.load())this_thread::yield();for(int i=0;i<500;i++)t.frame({12});}check(rclcpp::loops>0&&duty.back()==make_pair(1,7.f),"stub worker stops and joins with ROS ok=true");
cout<<n<<" checks passed. Stubbed PWM/LED/time/messages/ROS; no hardware or production node."<<endl;
}
'''


def main() -> int:
    artifacts = artifacts_dir()
    cpp = build_cpp()
    with tempfile.TemporaryDirectory(dir=artifacts, prefix="gesture-") as temp:
        exe = os.path.join(temp, "probe")
        env = os.environ.copy()
        env.update(TMPDIR=temp, CCACHE_DISABLE="1")
        build = subprocess.run(
            ["/usr/bin/g++", "-std=c++17", "-pthread", "-x", "c++", "-", "-o", exe],
            input=cpp,
            text=True,
            capture_output=True,
            cwd=temp,
            env=env,
        )
        if build.returncode != 0:
            (artifacts / "mapping_stub_build.log").write_text(
                build.stdout + build.stderr,
                encoding="utf-8",
            )
            raise subprocess.CalledProcessError(
                build.returncode,
                build.args,
                output=build.stdout,
                stderr=build.stderr,
            )
        if build.stderr:
            print(build.stderr, end="", file=sys.stderr)

        result = subprocess.run(
            [exe],
            text=True,
            capture_output=True,
            timeout=5,
            cwd=temp,
            env=env,
        )
        output = result.stdout + result.stderr
        print(output, end="")
        (artifacts / "mapping_stub.txt").write_text(output, encoding="utf-8")
        if result.returncode != 0:
            raise subprocess.CalledProcessError(
                result.returncode,
                [exe],
                output=result.stdout,
                stderr=result.stderr,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
