#include "gesture_control_node.h"

#include <fstream>
#include <string>
#include <sstream>
#include <vector>
#include <unordered_map>
#include <algorithm>
#include <thread>


GestureControlNode::GestureControlNode(): Node("GestureControlNode")
{

    RCLCPP_INFO(rclcpp::get_logger("GestureControlNode"), "Gesture Control Node subscribing to AI message topic...");
    this->declare_parameter<bool>("need_exchange", need_exchange_);
    need_exchange_ = this->get_parameter("need_exchange").as_bool();

    // 舵机中位：控制台「配置 -> 功能配置 -> 手势控制」里改，
    // start.py 读 config.json 的 gesture.left_duty / right_duty 后按
    // left_duty:=x right_duty:=y 传给 launch，再到这里的参数
    this->declare_parameter<double>("left_duty", static_cast<double>(DEFAULT_LEFT_DUTY));
    this->declare_parameter<double>("right_duty", static_cast<double>(DEFAULT_RIGHT_DUTY));
    const float left_duty = static_cast<float>(this->get_parameter("left_duty").as_double());
    const float right_duty = static_cast<float>(this->get_parameter("right_duty").as_double());
    // 走 stdout：launch 里带了 --log-level error，RCLCPP_INFO/WARN 都被过滤掉，
    // 而这行是排查"中位没生效"最有用的一条
    printf("[gesture] 初始位置: 左臂 %.2f / 右臂 %.2f（控制台「功能配置 -> 手势控制」可改）\n",
           left_duty, right_duty);
    fflush(stdout);

    if(need_exchange_ == false){
        robotLegs_ptr_ = std::make_unique<ActuatorsControl>(
            LEFT_LEG_PIN, RIGHT_LEG_PIN, left_duty, right_duty);
    } else {
        robotLegs_ptr_ = std::make_unique<ActuatorsControl>(
            RIGHT_LEG_PIN, LEFT_LEG_PIN, left_duty, right_duty);
    }
    


    robotLegs_ptr_->initializeLegs();


    smart_subscription_ =
        this->create_subscription<ai_msgs::msg::PerceptionTargets>(
            ai_msg_sub_topic_name_,
             rclcpp::QoS(1).reliable(),
            std::bind(&GestureControlNode::SmartTopicCallback,
                        this,
                        std::placeholders::_1));

    // Start the gesture control loop in a separate thread
    gesture_control_thread_ = std::thread(&GestureControlNode::gesture_control_loop, this); 
    RCLCPP_INFO(rclcpp::get_logger("GestureControlNode"), "---------------------");
}

GestureControlNode::~GestureControlNode() {
    stopping_.store(true);
    if (gesture_control_thread_.joinable()) {
        gesture_control_thread_.join();
    }
    if (gesture_ctrl_type_ == GestureCtrlType::Okay) {
        robotLegs_ptr_->clearGestureLight();
    }
    robotLegs_ptr_->relaxLegs();
}

void GestureControlNode::reset_gesture_locked() {
    gesture_value_ = 0;
    while (!gesture_value_queue.empty()) gesture_value_queue.pop();
}

void GestureControlNode::expire_locked(Clock::time_point now) {
    if (now - last_frame_ >= std::chrono::milliseconds(500)) {
        reset_gesture_locked();
    }
}

void GestureControlNode::gesture_control_loop() {
    rclcpp::WallRate loop_rate(30);
    while (!stopping_.load() && rclcpp::ok()) {
        control_step();
        loop_rate.sleep();
    }
}

void GestureControlNode::control_step() {
    GestureCtrlType next;
    {
        std::lock_guard<std::mutex> guard(gesture_mutex_);
        expire_locked(Clock::now());
        next = static_cast<GestureCtrlType>(gesture_value_);
    }
    // Do not hold the callback lock during blocking actuator sequences.
    if (gesture_ctrl_type_ == GestureCtrlType::Okay && next != GestureCtrlType::Okay) {
        robotLegs_ptr_->clearGestureLight();
    }
    gesture_ctrl_type_ = next;
    switch(gesture_ctrl_type_) {
        case GestureCtrlType::ThumbLeft:
            robotLegs_ptr_->lowerRightLeg(50);
            robotLegs_ptr_->liftLeftLeg(100);
            break;

        case GestureCtrlType::ThumbRight:
            robotLegs_ptr_->lowerLeftLeg(50);
            robotLegs_ptr_->liftRightLeg(100);
            break;

        case GestureCtrlType::ThumbUp:
        case GestureCtrlType::Awesome:
            robotLegs_ptr_->shakeEars();
            break;

        case GestureCtrlType::Okay:
            robotLegs_ptr_->flashingLight(100);
            break;

        case GestureCtrlType::Victory:
            robotLegs_ptr_->standStraight();
            break;

        case GestureCtrlType::None:
            robotLegs_ptr_->relaxLegs();
            break;

        default:
            robotLegs_ptr_->relaxLegs();
            break;
    }
}

void GestureControlNode::SmartTopicCallback(const ai_msgs::msg::PerceptionTargets::ConstSharedPtr msg) {
    int current = 0;
    bool has_gesture = false;
    for (const auto& target : msg->targets) {
        // Fusion may attach gestures to a person rather than a hand target.
        for (const auto& attr : target.attributes) {
            if (attr.type != "gesture") continue;
            has_gesture = true;
            // Compare before conversion so invalid/fractional IDs cannot trigger actions.
            for (auto id : {GestureCtrlType::Okay, GestureCtrlType::ThumbLeft,
                            GestureCtrlType::ThumbRight, GestureCtrlType::ThumbUp,
                            GestureCtrlType::Victory, GestureCtrlType::Awesome}) {
                if (attr.value == static_cast<int>(id)) {
                    current = std::max(current, static_cast<int>(id));
                }
            }
        }
    }

    std::lock_guard<std::mutex> guard(gesture_mutex_);
    const auto now = Clock::now();
    // Also expire on receipt: a new frame can arrive during a blocking action.
    expire_locked(now);
    last_frame_ = now;
    if (!has_gesture) {
        reset_gesture_locked();
        return;
    }
    gesture_value_queue.push(current);
    if (gesture_value_queue.size() > queue_len_limit_) gesture_value_queue.pop();

    // Keep the 25-frame mode; newest observation wins equal counts.
    std::unordered_map<int, int> counts;
    int best = 0;
    auto frames = gesture_value_queue;
    while (!frames.empty()) {
        const int value = frames.front();
        frames.pop();
        const int count = ++counts[value];
        if (count >= best) {
            best = count;
            gesture_value_ = value;
        }
    }
}
