#include "actuators_control.h"
#include <thread>
#include <chrono>
#include <iostream>


static int high_edge_time = 0;   // uint :0.1ms
static int cycle_time     = 200; // uint :0.1ms


ActuatorsControl::ActuatorsControl(int leftLegPin, int rightLegPin,
                                   float leftDuty, float rightDuty)
    : leftLegPin(leftLegPin), rightLegPin(rightLegPin),
      left_duty_(leftDuty), right_duty_(rightDuty), lamp_(4)
{}

ActuatorsControl::~ActuatorsControl() 
{}

bool ActuatorsControl::initializeLegs()
{

    pwmController_.addPWM(leftLegPin, 50);
    pwmController_.addPWM(rightLegPin, 50);

    pwmController_.startPWM(0, left_duty_);
    pwmController_.startPWM(1, right_duty_);

    relaxLegs(); // 抖动结束后放松腿部

    return true;
}

void ActuatorsControl::servoControl(int index, float duty){
    switch(index){
        case 0:
            pwmController_.setDutyCycle(0, left_duty_ + duty);
            break;
        case 1:
            pwmController_.setDutyCycle(1, right_duty_ + duty);
            break;
        default:
            std::cerr <<"Only 0 and 1 are supported"<< std::endl;
    }
    

}

void ActuatorsControl::liftLeftLeg(int speed) 
{
    if( robot_legs_state != ActuatorsState::Relaxed){};

    if(robot_legs_state != ActuatorsState::LiftLeft){
        pwmController_.setDutyCycle(0, left_duty_ - 5.0);
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
        robot_legs_state = ActuatorsState::LiftLeft;
    }

}

void ActuatorsControl::liftRightLeg(int speed) 
{

    if(robot_legs_state != ActuatorsState::Relaxed){};

    if(robot_legs_state != ActuatorsState::LiftRight){
        pwmController_.setDutyCycle(1, right_duty_ + 5.0);
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
        robot_legs_state = ActuatorsState::LiftRight;
    }


}

void ActuatorsControl::lowerLeftLeg(int speed) 
{

    if( robot_legs_state != ActuatorsState::Relaxed){};
    if(robot_legs_state != ActuatorsState::LiftRight){
        pwmController_.setDutyCycle(0, left_duty_);
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
    }

}

void ActuatorsControl::lowerRightLeg(int speed) 
{
    if( robot_legs_state != ActuatorsState::Relaxed){};

    if(robot_legs_state != ActuatorsState::LiftLeft){
        pwmController_.setDutyCycle(1, right_duty_); 
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
    }

}

void ActuatorsControl::standStraight() 
{
    
    if (robot_legs_state != ActuatorsState::Stand){
        pwmController_.setDutyCycle(0, left_duty_);
        pwmController_.setDutyCycle(1, right_duty_);
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
        pwmController_.setDutyCycle(0, left_duty_ + 2.0);
        pwmController_.setDutyCycle(1, right_duty_ - 2.0);
        robot_legs_state = ActuatorsState::Stand;
    }

}


void ActuatorsControl::relaxLegs() 
{
    if (robot_legs_state == ActuatorsState::Stand){
        for(int i = 0; i < 8; i++){
            pwmController_.setDutyCycle(0, left_duty_ + 2.0 - i * 0.25);
            pwmController_.setDutyCycle(1, right_duty_ - 2.0 + i * 0.25);
            std::this_thread::sleep_for(std::chrono::milliseconds(35));
        }
        robot_legs_state = ActuatorsState::Relaxed;
    }
    pwmController_.setDutyCycle(0, left_duty_);
    pwmController_.setDutyCycle(1, right_duty_);
    robot_legs_state = ActuatorsState::Relaxed;
}



void ActuatorsControl::flashingLight(int speed) 
{

    relaxLegs();
    lamp_.clear();
    std::this_thread::sleep_for(std::chrono::milliseconds(500));
    lamp_.set_all_same_color(0, 255, 0);
    std::this_thread::sleep_for(std::chrono::milliseconds(500));

    robot_legs_state = ActuatorsState::FlashingLight;

}


void ActuatorsControl::shakeEars(int speed) 
{
    if( robot_legs_state != ActuatorsState::Relaxed){};

    pwmController_.setDutyCycle(0, left_duty_ - 3.0);
    pwmController_.setDutyCycle(1, right_duty_ + 3.0);
    std::this_thread::sleep_for(std::chrono::milliseconds(300));

    for(int i = 0; i < 5; i ++) 
    {
        pwmController_.setDutyCycle(0, left_duty_ - 6.0);
        pwmController_.setDutyCycle(1, right_duty_ + 5.5);  
        std::this_thread::sleep_for(std::chrono::milliseconds(60));

        pwmController_.setDutyCycle(0, left_duty_ - 3.0);
        pwmController_.setDutyCycle(1, right_duty_ + 3.0);
        std::this_thread::sleep_for(std::chrono::milliseconds(60));
    }  
    robot_legs_state = ActuatorsState::ShakeEars;
}
